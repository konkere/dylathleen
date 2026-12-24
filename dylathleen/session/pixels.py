"""Lossless originals and bounded CARDINAL/32 replacements in native XCB byte order."""
import struct
from contextlib import contextmanager
from hashlib import sha256

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QImage, QPainter

from dylathleen.commons.icon_choices import IconChoice, _read
from dylathleen.commons.icons import MAX_LOCAL_BYTES, decode
from dylathleen.commons.window_files import _check_store
from dylathleen.session.x11 import MAX_ICON, Unavailable


def validate(data):
    if data is None:
        return
    if not data or len(data) > MAX_ICON:
        raise Unavailable()
    offset = 0
    for _ in range(64):
        if offset + 8 > len(data):
            break
        width, height = struct.unpack_from('=II', data, offset)
        if not (0 < width <= 4096 and 0 < height <= 4096):
            break
        offset += 8 + 4 * width * height
        if offset == len(data):
            return
    raise Unavailable()


def render(image):
    if image is None or image.isNull():
        raise Unavailable()
    data = bytearray()
    for size in (16, 24, 32, 48, 64, 96, 128):
        scaled = image.scaled(size, size, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        if scaled.isNull():
            raise Unavailable()
        canvas = QImage(size, size, QImage.Format_ARGB32)
        canvas.fill(Qt.transparent)
        painter = QPainter(canvas)
        painter.drawImage((size - scaled.width()) // 2, (size - scaled.height()) // 2, scaled)
        painter.end()
        data.extend(struct.pack('=II', size, size))
        data.extend(canvas.constBits().asstring(size * size * 4))
    return bytes(data)


@contextmanager
def committed(store, key, digest):
    # Read a committed choice under a shared lock. Never recover, publish or
    # touch a menu transaction in the session owner.
    with store._directory(blocking=False) as fd:
        if fd is None:
            raise Unavailable()
        _check_store(fd)
        choice = IconChoice(**store._read_index(fd)[key])
        if choice.digest != digest:
            raise Unavailable()
        yield fd, choice


def selected(store, key, digest):
    with committed(store, key, digest) as (fd, choice):
        data = _read(fd, choice.filename, MAX_LOCAL_BYTES)
        if not data.startswith(b'\x89PNG\r\n\x1a\n') or sha256(data).hexdigest() != digest:
            raise Unavailable()
        _check_store(fd)
    return render(decode(data))
