"""Small workspace symbols rendered from the bundled SVGs at the target scale."""
from functools import lru_cache
from pathlib import Path

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QIcon, QPixmap
from PyQt5.QtWidgets import QApplication

from dylathleen.view.util import resource


@lru_cache(maxsize=64)
def _source(name):
    if name.startswith('view-'):
        mode = name[5:]
        dividers = '' if mode == 'compact' else 'M7 7V21'
        if mode == 'full':
            dividers += 'M16 7V21'
        return ('<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" '
                'fill="none" stroke="currentColor" stroke-width="1.5">'
                '<rect x="2" y="3" width="20" height="18" rx="2"/>'
                f'<path d="M2 7H22{dividers}"/></svg>')
    return Path(resource.get_path(f'img/lucide/{name}.svg')).read_text()


@lru_cache(maxsize=256)
def _render(name, color, size, scale):
    svg = _source(name).replace('currentColor', color).replace('#767676', color).replace('#7189a2', color)
    # Only change the canvas dimensions. Coordinates inside the viewBox are invariant.
    pixels = round(size * scale)
    for dimension in ('width', 'height'):
        svg = svg.replace(f'{dimension}="24"', f'{dimension}="{pixels * 4}"', 1)
    image = QPixmap()
    image.loadFromData(svg.encode(), 'SVG')
    image = image.scaled(pixels, pixels, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    image.setDevicePixelRatio(scale)
    return image


def glyph_pixmap(name, color, size, scale=None):
    return _render(name, color, size, scale or QApplication.instance().devicePixelRatio())


def glyph_icon(name, color, size=16):
    return QIcon(glyph_pixmap(name, color, size))
