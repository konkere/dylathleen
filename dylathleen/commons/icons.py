"""Local icon sources are immutable snapshots. Only workers perform I/O."""
import re
import zlib
from hashlib import sha256
from pathlib import Path
from threading import Event
from time import monotonic
from typing import Iterator, Protocol


MAX_LOCAL_BYTES = 16 * 1024 * 1024
MAX_SIDE = 4096
PREVIEW_SIDE = 256  # 80 logical pixels in the inspector, including high DPI displays.

# Uncompressed 3144-byte sRGB profile rejected by libpng, independent of the PNG encoder.
_INCORRECT_SRGB = '2b3aa1645779a9e634744faf9b01e9102b0c9b88fd6deced7934df86b949af7e'


def _png_for_qt(content):
    """Omit only the known bad iCCP chunk in the reader's copy. Leave other diagnostics to libpng."""
    offset = 8
    while offset + 12 <= len(content):
        size = int.from_bytes(content[offset:offset + 4], 'big')
        kind = content[offset + 4:offset + 8]
        end = offset + size + 12
        if end > len(content) or kind in (b'IDAT', b'IEND'):
            break
        if kind == b'iCCP':
            chunk = content[offset + 4:end - 4]
            separator = chunk.find(b'\0', 4, 84)
            if (separator <= 4 or chunk[separator + 1:separator + 2] != b'\0'
                    or zlib.crc32(chunk) != int.from_bytes(content[end - 4:end], 'big')):
                break
            stream = zlib.decompressobj()
            try:
                profile = stream.decompress(chunk[separator + 2:], 3145)
            except zlib.error:
                break
            if (stream.eof and not stream.unused_data and len(profile) == 3144
                    and sha256(profile).hexdigest() == _INCORRECT_SRGB):
                return content[:offset] + content[end:]
            break
        offset = end
    return content


def decode(content, *, limit=MAX_LOCAL_BYTES):
    image, _ = decode_with_format(content, limit=limit)
    return image


# Qt 5 truncates arcs with adjacent large-arc and sweep flags, e.g. A2 2 0 006 4.
# Only select a renderer here. Leave the path and its number parsing to librsvg.
_COMPACT_ARC = re.compile(
    rb'[Aa]\s*(?:[+\-.\deE]+[\s,]+[+\-.\deE]+|\d*\.\d*\.\d+)'  # radii, including .5.5
    rb'[\s,]+[+\-.\deE]+[\s,]+[01][01]'  # rotation and adjacent flags
)


def needs_svg_fallback(content):
    # Qt 5 cannot resolve paint servers backed by a pattern.
    if b'pattern' in content and re.search(rb'<(?:[\w.-]+:)?pattern\b', content):
        return True
    if b'path' in content and _COMPACT_ARC.search(content):
        return True
    # Qt 5 parses <use> but cannot resolve its target when that target is a <symbol>.
    return (b'symbol' in content and b'use' in content
            and re.search(rb'<(?:[\w.-]+:)?symbol\b', content) is not None
            and re.search(rb'<(?:[\w.-]+:)?use\b', content) is not None)


def decode_with_format(content, *, limit=MAX_LOCAL_BYTES):
    """Bound the input and declared dimensions before asking Qt to allocate the preview."""
    # Import Qt only for callers rendering or validating an image.
    from PyQt5.QtCore import QBuffer, QIODevice, QSize, Qt
    from PyQt5.QtGui import QImageReader

    if not content or len(content) > limit:
        return None, None
    if content.startswith(b'\x89PNG\r\n\x1a\n'):
        content = _png_for_qt(content)
    elif needs_svg_fallback(content):
        from dylathleen.commons.icon_import import import_image
        image = import_image(content, 'svg')
        return (image, 'svg') if image is not None else (None, None)
    buffer = QBuffer()
    buffer.setData(content)
    buffer.open(QIODevice.ReadOnly)
    reader = QImageReader(buffer)
    size = reader.size()
    if size.isEmpty() or max(size.width(), size.height()) > MAX_SIDE:
        return None, None
    image_format = bytes(reader.format()).decode('ascii')
    if max(size.width(), size.height()) > PREVIEW_SIDE:
        reader.setScaledSize(size.scaled(QSize(PREVIEW_SIDE, PREVIEW_SIDE), Qt.KeepAspectRatio))
    image = reader.read()
    if not image.isNull():
        return image, image_format
    return None, None


class RepositorySource(Protocol):
    path: Path

    def download(self, limit: int, cancelled: Event) -> bytes | None:
        ...

    def alternatives(self, limit: int, cancelled: Event) -> Iterator[tuple[str, bytes]]:
        ...

    def store(self, content: bytes):
        ...

    def invalid_image(self):
        ...


class LocalIcons(Protocol):
    cache_first: bool

    def candidates(self, limit: int, cancelled: Event) -> Iterator[Path | bytes]:
        ...


def confined_file(path: Path, directory: Path) -> Path | None:
    """Only follow exports and other symlinks into the selected deployment."""
    try:
        if not path.is_file():
            return None
        resolved = path.resolve(strict=True)
        if resolved.is_relative_to(directory):
            return resolved
    except (OSError, RuntimeError, ValueError):
        return None


def read_response(response, limit, cancelled, deadline):
    """Bound streamed images even without a reliable Content-Length."""
    if response.status_code != 200 or int(response.headers.get('Content-Length', 0)) > limit:
        return
    data = bytearray()
    for chunk in response.iter_content(65536):
        if cancelled.is_set() or monotonic() >= deadline or len(data) + len(chunk) > limit:
            return
        data.extend(chunk)
    return bytes(data)
