from functools import lru_cache
from pathlib import Path
from string import Template

from PyQt5.QtGui import QColor

from dylathleen.view.qt.inspector import ICON_AREA
from dylathleen.view.util import resource


LIGHT = dict(
    current='#28785c', uncertain='#876000', outdated='#a83e48',
    background='#f4f6f8', surface='#ffffff', soft='#edf1f5', line='#d6dce3',
    text='#273444', muted='#5d6b7b', disabled='#6d7988', accent='#426d9c',
    primary='#426d9c', primary_text='#ffffff', selected='#e0eaf6', stripe='#f7f9fb',
    hover='#edf2f7', green='#28785c', warning='#96591b', red='#a83e48', check='check-white',
)

DARK = dict(
    current='#85c9a9', uncertain='#f5cb65', outdated='#f49499',
    background='#242a32', surface='#2c333d', soft='#303945', line='#46515e',
    text='#e5e9ef', muted='#a3afbf', disabled='#9ba6b7', accent='#83a5ce',
    primary='#3c638d', primary_text='#ffffff', selected='#354b65', stripe='#29313b',
    hover='#374352', green='#85c9a9', warning='#e1b06b', red='#e78d94', check='check-white',
)

DRACULA = dict(
    current='#50fa7b', uncertain='#f1fa8c', outdated='#ff5555',
    background='#21222c', surface='#282a36', soft='#343746', line='#51566c',
    text='#f8f8f2', muted='#bcc4dc', disabled='#a5afcd', accent='#bd93f9',
    primary='#bd93f9', primary_text='#282a36', selected='#44475a', stripe='#2f3140',
    hover='#353747', green='#50fa7b', warning='#ffb86c', red='#ff6e6e', check='check-dark',
)

WORKSPACE_PALETTES = {'workspace-light': LIGHT, 'workspace-dark': DARK, 'workspace-dracula': DRACULA}
LEGACY_THEMES = {
    'light': 'workspace-light',
    'darcula': 'workspace-dark',
    'knight': 'workspace-dark',
    'sublime': 'workspace-dark',
}


def workspace_theme_key(theme_key):
    return LEGACY_THEMES.get(theme_key, theme_key)


@lru_cache(maxsize=1)
def _stylesheet():
    return Template(Path(resource.get_path('style/workspace.qss')).read_text(encoding='utf-8'))


def apply_workspace_style(window, theme_key):
    palette = WORKSPACE_PALETTES.get(workspace_theme_key(theme_key), LIGHT)
    window.table_apps.description_color = QColor(palette['muted'])
    # A style sheet min-height replaces the minimum a widget sets itself, so the sheet owns the launch icon size.
    window.setStyleSheet(_stylesheet().substitute(palette, icons=resource.get_path('img/workspace'), icon_area=ICON_AREA))
    window.inspector.colors = palette
    window.inspector.render(force=True)
