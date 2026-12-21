"""Decode an untrusted, static PNG or SVG in a short-lived process."""
import re
import subprocess
import sys
from pathlib import Path

if __name__ == '__main__':
    # The DEB launcher also uses isolated Python with the package outside site-packages.
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from dylathleen.commons.icons import MAX_LOCAL_BYTES, MAX_SIDE, PREVIEW_SIDE, decode_with_format, uses_svg_symbols


def import_image(content, fmt):
    """Only rasterized preview pixels cross back into the application."""
    from PyQt5.QtGui import QImage

    if fmt not in ('png', 'svg') or not content or len(content) > MAX_LOCAL_BYTES:
        return
    try:
        result = subprocess.run([sys.executable, '-I', __file__, fmt], input=content, timeout=5,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return
    if not result.returncode and result.stdout:
        image = QImage.fromData(result.stdout, 'PNG')
        if not image.isNull():
            return image


def _static_png(content):
    # Qt 5 can silently return just the first frame of an APNG.
    if not content.startswith(b'\x89PNG\r\n\x1a\n'):
        return False
    offset = 8
    while offset + 12 <= len(content):
        size = int.from_bytes(content[offset:offset + 4], 'big')
        kind = content[offset + 4:offset + 8]
        offset += size + 12
        if kind in (b'acTL', b'fcTL', b'fdAT'):
            return False
        if kind == b'IEND':
            return size == 0 and offset == len(content)
    return False


def _static_svg(content):
    from PyQt5.QtCore import QXmlStreamReader

    # Disallow embedded files, external references and animation before invoking Qt SVG.
    unsafe = re.compile(r'''@import|url\s*\((?!\s*['"]?#)''', re.I)
    reader = QXmlStreamReader(content)
    root = False
    while not reader.atEnd():
        reader.readNext()
        if reader.isDTD() or reader.isEntityReference() or reader.isProcessingInstruction():
            return False
        if reader.isCharacters() and unsafe.search(reader.text()):
            return False
        if reader.isStartElement():
            name = reader.name().lower()
            if not root and name != 'svg':
                return False
            root = True
            if name in ('image', 'script', 'foreignobject', 'set') or name.startswith('animate'):
                return False
            for attribute in reader.attributes():
                if attribute.name().lower() == 'href' and not attribute.value().startswith('#'):
                    return False
                if unsafe.search(attribute.value()):
                    return False
    return root and not reader.hasError()


def _render_symbols(content, side=PREVIEW_SIDE):
    """Render the checked SVG bytes with the GTK loader, without a base URI or a display."""
    import gi
    gi.require_version('GdkPixbuf', '2.0')
    from gi.repository import GdkPixbuf, GLib

    rejected = False

    def prepare(loader, width, height):
        nonlocal rejected
        if min(width, height) <= 0 or max(width, height) > MAX_SIDE:
            rejected = True
            loader.set_size(1, 1)
        else:
            scale = side / max(width, height)
            loader.set_size(max(1, round(width * scale)), max(1, round(height * scale)))

    try:
        loader = GdkPixbuf.PixbufLoader.new_with_type('svg')
        loader.connect('size-prepared', prepare)
        loader.write(content)
        loader.close()
        pixels = loader.get_pixbuf()
        if not rejected and pixels and max(pixels.get_width(), pixels.get_height()) <= side:
            ok, png = pixels.save_to_bufferv('png', [], [])
            if ok:
                return png
    except GLib.Error:
        return


def _render(fmt):
    import resource
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_AS, (512 * 1024 ** 2,) * 2)
    resource.setrlimit(resource.RLIMIT_CPU, (4, 4))
    from PyQt5.QtCore import QBuffer, QIODevice

    content = sys.stdin.buffer.read(MAX_LOCAL_BYTES + 1)
    if len(content) > MAX_LOCAL_BYTES or not (_static_png(content) if fmt == 'png' else _static_svg(content)):
        return
    if fmt == 'svg':
        if uses_svg_symbols(content):
            png = _render_symbols(content)
            if png:
                sys.stdout.buffer.write(png)
            return
        # Text in otherwise static icons needs Qt font metrics, even without a display.
        from PyQt5.QtGui import QGuiApplication
        app = QGuiApplication(['icon-import', '-platform', 'offscreen'])
        app.setQuitOnLastWindowClosed(False)
    image, detected = decode_with_format(content)
    if image is not None and detected == fmt:
        buffer = QBuffer()
        buffer.open(QIODevice.WriteOnly)
        if image.save(buffer, 'PNG'):
            sys.stdout.buffer.write(bytes(buffer.data()))


if __name__ == '__main__':
    _render(sys.argv[1])
