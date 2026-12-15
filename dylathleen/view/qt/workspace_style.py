from functools import lru_cache
from pathlib import Path
from string import Template

from PyQt5.QtGui import QColor, QFontInfo, QPalette
from PyQt5.QtWidgets import QApplication

from dylathleen.stylesheet import WORKSPACE_PALETTES, workspace_theme_key
from dylathleen.view.qt.inspector import ICON_AREA
from dylathleen.view.util import resource


def application_palette(key):
    colors = WORKSPACE_PALETTES[key]
    palette = QPalette(QColor(colors['surface']))
    roles = {
        'background': (QPalette.Window,), 'surface': (QPalette.Base, QPalette.Button, QPalette.ToolTipBase),
        'text': (QPalette.WindowText, QPalette.Text, QPalette.ButtonText, QPalette.ToolTipText,
                 QPalette.HighlightedText),
        'muted': (QPalette.PlaceholderText,), 'accent': (QPalette.Link, QPalette.LinkVisited),
        'selected': (QPalette.Highlight,), 'stripe': (QPalette.AlternateBase,),
        'line': (QPalette.Mid,), 'soft': (QPalette.Midlight,), 'red': (QPalette.BrightText,),
    }
    for token, group in roles.items():
        for role in group:
            palette.setColor(role, QColor(colors[token]))
    for role in (*roles['text'], QPalette.PlaceholderText):
        palette.setColor(QPalette.Disabled, role, QColor(colors['disabled']))
    return palette


@lru_cache(maxsize=2)
def _template(name):
    return Template(Path(resource.get_path(f'style/{name}.qss')).read_text(encoding='utf-8'))


def _sizes():
    # Qt has already applied the desktop DPI. Keep type hierarchy relative to the chosen font.
    px = QFontInfo(QApplication.font()).pixelSize()
    return dict(control=max(28, px + 9), small=max(1, round(px * .78)), compact=max(1, round(px * .85)),
                heading=px + 9, title=px + 4, count=px + 2)


def _render(name, colors, sizes):
    return _template(name).substitute(colors, icons=resource.get_path('img/workspace'), icon_area=ICON_AREA,
                                      radius=5, gap=6, inset=8, **sizes)


def common_style(key):
    return _render('common', WORKSPACE_PALETTES[key], _sizes())


def apply_workspace_style(window, theme_key):
    colors = WORKSPACE_PALETTES[workspace_theme_key(theme_key)]
    window.table_apps.description_color = QColor(colors['muted'])
    sizes = _sizes()
    window.setStyleSheet(_render('workspace', colors, sizes))
    window.update_navigation_icons(colors)
    window.table_apps.theme_buttons(colors)
    window.type_navigator.theme_icons(colors)
    window.inspector.fit_overview(sizes['small'], sizes['compact'])
    window.inspector.colors = colors
    window.inspector.render(force=True)
