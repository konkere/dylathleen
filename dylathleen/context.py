import sys
from logging import Logger
from typing import Tuple

from PyQt5.QtGui import QFont, QFontDatabase
from PyQt5.QtWidgets import QApplication

from dylathleen.stylesheet import workspace_theme_key
from dylathleen.view.qt.workspace_style import application_palette, common_style
from dylathleen.view.core.profile import get_profile
from dylathleen.view.qt.qt_utils import no_cyclic_collection
from dylathleen.view.util import util, translation
from dylathleen.view.util.translation import I18n

DEFAULT_I18N_KEY = 'en'


def new_qt_application(app_config: dict, logger: Logger, quit_on_last_closed: bool = False, name: str = None) -> QApplication:
    profile = get_profile()
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(quit_on_last_closed)  # otherwise windows opened through the tray icon kill the application when closed
    app.setApplicationName(name if name else profile.title)
    app.setDesktopFileName(profile.command)
    app.setApplicationVersion(profile.version)
    app.setWindowIcon(util.get_default_icon()[1])

    ui = app_config['ui']
    app.setStyle('Fusion')
    apply_font(app, ui.get('font_family'), ui.get('font_size'), ui.get('font_style'))
    set_theme(ui['theme'], app, logger)
    return app


def _gen_i18n_data(app_config: dict, locale_dir: str) -> Tuple[str, dict, str, dict]:
    i18n_key, current_i18n = translation.get_locale_keys(app_config['locale'], locale_dir=locale_dir)
    default_i18n = translation.get_locale_keys(DEFAULT_I18N_KEY, locale_dir=locale_dir)[1] if i18n_key != DEFAULT_I18N_KEY else {}
    return i18n_key, current_i18n, DEFAULT_I18N_KEY, default_i18n


def generate_i18n(app_config: dict, locale_dir: str) -> I18n:
    return I18n(*_gen_i18n_data(app_config, locale_dir))


def update_i18n(app_config, locale_dir: str, i18n: I18n) -> I18n:
    cur_key, cur_dict, def_key, def_dict = _gen_i18n_data(app_config, locale_dir)

    if i18n.current_key == cur_key:
        i18n.current.update(cur_dict)

    i18n.default.update(def_dict)
    return i18n


def apply_style_sheet(app: QApplication, style_sheet: str):
    # Qt walks every widget while the sheet is applied, see no_cyclic_collection.
    with no_cyclic_collection():
        app.setStyleSheet(style_sheet)


def apply_font(app: QApplication, family=None, size=None, style=None):
    """Missing or unavailable preferences independently restore the desktop defaults."""
    if app.property('system_font') is None:
        app.setProperty('system_font', app.font())
    font = QFont(app.property('system_font'))
    family = family.strip() if isinstance(family, str) else ''
    fonts = QFontDatabase()
    if family in fonts.families():
        font.setFamily(family)
    if style in fonts.styles(font.family()):
        selected = fonts.font(font.family(), style, max(1, font.pointSize()))
        font.setWeight(selected.weight())
        font.setStyle(selected.style())
        font.setStyleName(selected.styleName())
    if type(size) in (float, int) and 0 < size <= 512:
        font.setPointSizeF(size)
    with no_cyclic_collection():
        app.setFont(font)


def set_theme(theme_key: str, app: QApplication, logger: Logger):
    key = workspace_theme_key(theme_key)
    with no_cyclic_collection():
        app.setPalette(application_palette(key))
        app.setStyleSheet(common_style(key))
    logger.info('Built-in theme: %s', key)
