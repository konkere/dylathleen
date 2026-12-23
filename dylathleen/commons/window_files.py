"""Reversible, per-profile hicolor overrides. Caller holds the icon store's exclusive lock."""
import errno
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
from dylathleen.commons.harbor import mark_created
from dylathleen.commons.icon_choices import IconChoices, _encode, _read, _write
from dylathleen.commons.menu_entries import directories, MenuError

SIZES = ('16', '32')
INSTANCE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,126}')


def journal(key):
    return '.window-' + sha256(key.encode()).hexdigest() + '.json'


def theme():
    return directories()[0].parent / 'icons/hicolor'


def themes():
    return theme(), Path.home() / '.icons/hicolor'


def folder(size, root=None):
    if size not in SIZES or (root is not None and root not in themes()):
        raise MenuError()
    return (root or theme()) / f'{size}x{size}/apps'


class DirectoryError(OSError):
    """Report the component which failed, even when opened relative to a descriptor."""

    def __init__(self, reason, path, info=None, error=None):
        super().__init__(f'{reason}: {path}')
        self.reason = reason
        self.path = path
        self.boundary = None
        self.details = errno.errorcode.get(error.errno, '') if error else ''
        if info:
            mode = f'UID {info.st_uid}, GID {info.st_gid}, {stat.S_IMODE(info.st_mode):04o}'
            self.details = f'{mode} ({self.details})' if self.details else mode


@contextmanager
def _walk(path, boundary, *, create=False, store=False, harbor=False, make_root=False):
    """Open from / without following links. Only the journal may cross a shared parent."""
    uid = os.geteuid()
    home = Path.home()
    if (not uid or not home.is_absolute() or home == Path('/') or '..' in path.parts
            or (not harbor and not boundary.is_relative_to(home)) or not path.is_relative_to(boundary)):
        raise DirectoryError('directory', boundary)
    flags = os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW
    with ExitStack() as stack:
        fd = os.open('/', flags)
        stack.callback(os.close, fd)
        owner = os.fstat(fd).st_uid
        private = False
        shared = None
        current = Path('/')
        hicolor = None
        for part in path.parts[1:]:
            current /= part
            created = False
            try:
                if create and ((current != boundary or make_root) and current.is_relative_to(boundary)
                               or not harbor and current != home and current.is_relative_to(home)
                               and boundary.is_relative_to(current)):
                    try:
                        os.mkdir(part, 0o700, dir_fd=fd)
                        created = True
                        os.fsync(fd)
                    except FileExistsError:
                        pass
                fd = os.open(part, flags, dir_fd=fd)
            except OSError as error:
                # Best effort only. Never follow a rejected link or retry the open.
                try:
                    info = os.stat(part, dir_fd=fd, follow_symlinks=False)
                except OSError:
                    info = None
                raise DirectoryError('directory', current, info, error) from error
            stack.callback(os.close, fd)
            info = os.fstat(fd)
            if info.st_uid not in (owner, uid) or (current.is_relative_to(boundary) and info.st_uid != uid):
                raise DirectoryError('owner', current, info)
            if harbor and current.is_relative_to(boundary) and info.st_mode & 0o022:
                raise DirectoryError('writable', current, info)
            if harbor and created:
                mark_created(current, fd)
            if info.st_uid == uid and not info.st_mode & 0o077:
                private = True
            if not private and info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX:
                error = DirectoryError('writable', current, info)
                if (not store or info.st_mode & 0o002 or info.st_uid != uid
                        or current == home or not current.is_relative_to(home)
                        or not boundary.is_relative_to(current) or boundary == current):
                    raise error
                shared = shared or error
            # A private data directory is required *before* opening the journal
            # below a group-writable ancestor. Never publish there via this exception.
            if shared and current == boundary and info.st_mode & 0o077:
                shared.boundary = DirectoryError('private', current, info)
                raise shared
            if not store and current == path.parent.parent:
                hicolor = fd
        yield fd, hicolor, shared


def _check_store(fd):
    store = IconChoices()
    directory = store.directory
    legacy = bool(store._fixed)
    with _walk(directory, directory.parent.parent if legacy else directory.parent,
               store=legacy, harbor=not legacy) as (current, _, shared):
        if not os.path.sameopenfile(current, fd):
            raise DirectoryError('directory', directory)
        return shared


@contextmanager
def _open(size, create, root=None):
    root = root or theme()
    with _walk(folder(size, root), root.parent.parent, create=create) as (fd, hicolor, _):
        if create and not os.access('.', os.W_OK | os.X_OK, dir_fd=fd, effective_ids=True):
            raise DirectoryError('directory', folder(size, root), os.fstat(fd))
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
        _check_store(fd)
        # Publication still depends on the GTK data root, independently
        # of the location of our private index and original PNGs.
        data = theme().parent.parent
        try:
            with _walk(data, data, store=True) as (_, _, self.shared):
                pass
        except DirectoryError as error:
            if not isinstance(error.__cause__, FileNotFoundError):
                raise
            self.shared = None
        try:
            self.data = json.loads(_read(fd, self.path, 65536))
            self.recorded = True
        except FileNotFoundError:
            self.recorded = False
            primary, alternate = themes()
            self.data = dict(key=key, root=str(alternate if self.shared else primary), files={})
        if (self.data['key'] != key or self.data['root'] not in {str(root) for root in themes()}
                or not set(self.data['files']).issubset(SIZES)):
            raise MenuError()
        self.root = Path(self.data['root'])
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
        _check_store(self.fd)
        _write(self.fd, self.path, json.dumps(self.data).encode(), replace=True)
        self.recorded = True
        os.fsync(self.fd)

    def _recover(self):
        step = self.data['pending']
        size, tmp = step['size'], step['temporary']
        if (not re.fullmatch(r'\.dylathleen-menu-[a-f0-9]{32}', tmp)
                or step['folder'] != str(folder(size, self.root)) or step['name'] != self.name):
            raise MenuError()
        with _open(size, False, self.root) as (fd, hicolor):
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
            with _open(size, False, self.root) as (fd, _):
                _verify(fd, self.name, record)

    def _switch(self, size, content):
        old = self.files.get(size)
        new = dict(revision=uuid4().hex) if content else None

        def begin(step):
            step.update(size=size, record=new)
            self.data['pending'] = step
            self._save()

        with _open(size, content is not None, self.root) as (fd, _):
            def check():
                with _open(size, False, self.root) as (current, _):
                    if not os.path.sameopenfile(current, fd):
                        raise MenuError()
                _verify(fd, self.name, old)

            menu_files.switch(fd, self.name, old and old['file'], content, new, begin, check,
                              extra={'purpose': 'window'}, folder=folder(size, self.root))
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
        conflict = None
        for size in tuple(self.files):
            try:
                self._switch(size, None)
            except (OSError, ValueError) as error:
                if 'pending' in self.data:
                    raise
                conflict = error
        if conflict:
            raise conflict
        if self.recorded:
            _check_store(self.fd)
            os.unlink(self.path, dir_fd=self.fd)
            self.recorded = False
            os.fsync(self.fd)
