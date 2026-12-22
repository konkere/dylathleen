"""Reversible, per-profile hicolor overrides. Caller holds the icon store's exclusive lock."""
import json
import os
import re
import stat
from contextlib import contextmanager, ExitStack
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QImage, QPainter

from dylathleen.commons import menu_files
from dylathleen.commons.icon_choices import _encode, _read, _write
from dylathleen.commons.menu_entries import directories, MenuError

SIZES = ('16', '32')
INSTANCE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,126}')


def journal(key):
    return '.window-' + sha256(key.encode()).hexdigest() + '.json'


def theme():
    return directories()[0].parent / 'icons/hicolor'


def folder(size):
    if size not in SIZES:
        raise MenuError()
    return theme() / f'{size}x{size}/apps'


@contextmanager
def _open(size, create):
    root = directories()[0].parent
    if not os.geteuid() or not root.is_relative_to(Path.home()) or root == Path('/'):
        raise MenuError()
    flags = os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW
    with ExitStack() as stack:
        fd = os.open('/', flags)
        stack.callback(os.close, fd)
        owner = os.fstat(fd).st_uid
        private = False
        for depth, part in enumerate(folder(size).parts[1:], 2):
            if create and depth > len(root.parts):
                try:
                    os.mkdir(part, 0o700, dir_fd=fd)
                    os.fsync(fd)
                except FileExistsError:
                    pass
            fd = os.open(part, flags, dir_fd=fd)
            stack.callback(os.close, fd)
            info = os.fstat(fd)
            if info.st_uid == os.geteuid() and not info.st_mode & 0o077:
                private = True
            if (info.st_uid not in (owner, os.geteuid())
                    or depth >= len(root.parts) and info.st_uid != os.geteuid()):
                raise MenuError()
            if not private and info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX:
                raise MenuError()
            if depth == len(root.parts) + 2:
                hicolor = fd
        yield fd, hicolor


def _verify(fd, name, record):
    if record is None:
        if menu_files.read_at(fd, name)[0] is not None:
            raise MenuError()
    elif not record['marked'] or menu_files.verify(fd, name, record)[0] != record['file']:
        raise MenuError()


def _png(image, size):
    side = int(size)
    icon = QImage(side, side, QImage.Format_ARGB32)
    icon.fill(Qt.transparent)
    scaled = image.scaled(side, side, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    painter = QPainter(icon)
    painter.drawImage((side - scaled.width()) // 2, (side - scaled.height()) // 2, scaled)
    painter.end()
    return _encode(icon)


class Overrides:
    """Journal each rename separately, including the displaced inode until verified."""

    def __init__(self, fd, key):
        self.fd = fd
        self.key = key
        self.path = journal(key)
        try:
            self.data = json.loads(_read(fd, self.path, 65536))
        except FileNotFoundError:
            self.data = dict(key=key, root=str(theme()), files={})
        if (self.data['key'] != key or self.data['root'] != str(theme())
                or not set(self.data['files']).issubset(SIZES)):
            raise MenuError()
        if 'pending' in self.data:
            self._recover()

    @property
    def instance(self):
        name = self.data.get('instance')
        if not INSTANCE.fullmatch(name or '') or '..' in name:
            raise MenuError()
        return name

    @property
    def name(self):
        return self.instance + '.png'

    @property
    def files(self):
        return self.data['files']

    def _save(self):
        _write(self.fd, self.path, json.dumps(self.data).encode(), replace=True)
        os.fsync(self.fd)

    def _recover(self):
        step = self.data['pending']
        size, tmp = step['size'], step['temporary']
        if not re.fullmatch(r'\.dylathleen-menu-[a-f0-9]{32}', tmp):
            raise MenuError()
        with _open(size, False) as (fd, hicolor):
            actual = menu_files.read_at(fd, self.name)[0]
            before, after = self.files.get(size), step['record']
            if actual == step['after']:
                current, displaced = after, before
            elif actual == step['before']:
                current, displaced = before, after
            else:
                raise MenuError()
            _verify(fd, self.name, current)
            if menu_files.read_at(fd, tmp)[0] is not None:
                _verify(fd, tmp, displaced)
                os.unlink(tmp, dir_fd=fd)
            os.fsync(fd)
            os.utime(hicolor, None)
            os.fsync(hicolor)
            if current:
                self.files[size] = current
            else:
                self.files.pop(size, None)
            del self.data['pending']
            self._save()

    def verify(self):
        for size, record in self.files.items():
            with _open(size, False) as (fd, _):
                _verify(fd, self.name, record)

    def _switch(self, size, content):
        old = self.files.get(size)
        new = dict(revision=uuid4().hex) if content else None

        def begin(step):
            step.update(size=size, record=new)
            self.data['pending'] = step
            self._save()

        with _open(size, content is not None) as (fd, _):
            def check():
                with _open(size, False) as (current, _):
                    if not os.path.sameopenfile(current, fd):
                        raise MenuError()
                _verify(fd, self.name, old)

            menu_files.switch(fd, self.name, old and old['file'], content, new, begin, check,
                              extra={'purpose': 'window'}, folder=folder(size))
        self._recover()

    def publish(self, instance, binding, digest, image):
        if self.files and self.instance != instance:
            raise MenuError()
        self.data.update(instance=instance, binding=binding)
        self.data.pop('digest', None)
        self.verify()
        for size in SIZES:
            content = _png(image, size)
            if size not in self.files or self.files[size]['file'][-1] != sha256(content).hexdigest():
                self._switch(size, content)
        self.data['digest'] = digest
        self._save()

    def withdraw(self):
        if 'pending' in self.data:
            self._recover()
        conflict = False
        for size in tuple(self.files):
            try:
                self._switch(size, None)
            except (OSError, ValueError):
                if 'pending' in self.data:
                    raise
                conflict = True
        if conflict:
            raise MenuError()
        if self.data.get('instance'):
            os.unlink(self.path, dir_fd=self.fd)
            os.fsync(self.fd)
