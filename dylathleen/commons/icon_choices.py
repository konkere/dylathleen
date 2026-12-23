"""Private per-installation choices. Source labels are descriptive, never paths to read."""
import fcntl
import json
import logging
import os
import re
import stat
from contextlib import contextmanager, ExitStack, nullcontext
from dataclasses import asdict, dataclass, replace
from hashlib import sha256
from uuid import uuid4

from dylathleen.commons import harbor, menu_files, menu_icons
from dylathleen.commons.menu_entries import ExternalEdit, MenuError
from dylathleen.commons.icons import MAX_LOCAL_BYTES, MAX_SIDE, decode
from dylathleen.view.core.profile import get_profile

_INDEX = 'choices-v1.json'
_INDEX_LIMIT = 4 * 1024 * 1024


def icon_key(model) -> str | None:
    if model.installed and model.is_application():
        fields = model.get_icon_identity()
        if fields and all(isinstance(part, str) and '\0' not in part for part in fields):
            return json.dumps([1, model.get_type(), *fields], separators=(',', ':'))


@dataclass(frozen=True)
class IconChoice:
    source: str
    location: str
    digest: str
    menu: dict | None = None

    def __post_init__(self):
        if ((self.menu is not None and not isinstance(self.menu, dict))
                or not all(isinstance(s, str) and s and len(s) <= 4096 and '\0' not in s
                    for s in (self.source, self.location)) or not isinstance(self.digest, str)
                or not re.fullmatch('[a-f0-9]{64}', self.digest)):
            raise ValueError('Invalid icon choice')

    @property
    def filename(self):
        return self.digest + '.png'


def _encode(image):
    # Store pixels from the confirmed QImage. Never reopen the original or retain SVG references.
    from PyQt5.QtCore import QBuffer, QIODevice
    from PyQt5.QtGui import QImage

    if not isinstance(image, QImage) or image.isNull() or max(image.width(), image.height()) > MAX_SIDE:
        raise ValueError('Invalid icon dimensions')
    buffer = QBuffer()
    buffer.open(QIODevice.WriteOnly)
    if not image.save(buffer, 'PNG') or buffer.size() > MAX_LOCAL_BYTES:
        raise ValueError('Could not encode application icon')
    return bytes(buffer.data())


def _read(fd, name, limit):
    flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
    with os.fdopen(os.open(name, flags, dir_fd=fd), 'rb') as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1
                or not 0 < info.st_size <= limit):
            raise ValueError('Unsafe icon file')
        data = stream.read(info.st_size + 1)
        if len(data) != info.st_size:
            raise ValueError('Icon file changed during read')
        return data


def _write(fd, name, data, *, replace=False, prepared=None):
    temporary = '.' + uuid4().hex
    handle = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=fd)
    try:
        with os.fdopen(handle, 'wb') as stream:
            stream.write(data)
            stream.flush()
            if name.endswith('.png'):
                # Only a newly created copy can acquire a receipt. A matching
                # pre-existing file is readable, but does not become disposable.
                menu_files.mark(handle, menu_files.stamp(os.fstat(handle), data), 'personal')
            os.fsync(handle)
            if prepared:
                prepared(name, menu_files.stamp(os.fstat(handle), data))
        if replace:
            os.replace(temporary, name, src_dir_fd=fd, dst_dir_fd=fd)
        else:
            os.link(temporary, name, src_dir_fd=fd, dst_dir_fd=fd)
    finally:
        try:
            os.unlink(temporary, dir_fd=fd)
        except FileNotFoundError:
            pass


class IconChoices:
    """Blocking store for workers. Publish complete, immutable copies before the index."""

    def __init__(self):
        profile = get_profile()
        self._fixed = profile.data_dir / 'icons' if profile.preview else None

    @property
    def directory(self):
        return self._fixed or harbor.current() / 'icons'

    @directory.setter
    def directory(self, path):
        self._fixed = path

    @contextmanager
    def _directory(self, *, write=False, create=False, blocking=True):
        with (nullcontext() if self._fixed else harbor.guard(create=create, blocking=blocking)):
            path = self.directory
            with self.open_at(path, create=create, write=write, blocking=blocking,
                              legacy=bool(self._fixed)) as fd:
                if path != self.directory:
                    raise BlockingIOError('Harbor changed')
                yield fd

    @staticmethod
    @contextmanager
    def open_at(path, *, create=False, write=False, blocking=True, legacy=False, moving=False):
        from dylathleen.commons.window_files import _walk, DirectoryError

        with ExitStack() as stack:
            try:
                if legacy:
                    # Preview has an independent XDG tree.
                    if create:
                        path.parent.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                    fd, _, _ = stack.enter_context(_walk(path, path.parent.parent, store=True, create=create))
                else:
                    # Never recreate a configured root on a missing volume.
                    make_root = moving or path.parent == harbor.root({})
                    fd, _, _ = stack.enter_context(_walk(path, path.parent, create=create,
                                                         harbor=True, make_root=make_root))
            except DirectoryError as error:
                if not create and isinstance(error.__cause__, FileNotFoundError):
                    if legacy or path.parent == harbor.root({}) or error.path == path:
                        yield None
                        return
                raise
            mode = fcntl.LOCK_EX if write else fcntl.LOCK_SH
            fcntl.flock(fd, mode if blocking else mode | fcntl.LOCK_NB)
            yield fd

    @staticmethod
    def _read_index(fd):
        if fd is None:
            return {}
        try:
            data = _read(fd, _INDEX, _INDEX_LIMIT)
        except FileNotFoundError:
            return {}
        try:
            choices = json.loads(data)
        except RecursionError as error:
            raise ValueError('Invalid icon index') from error
        if not isinstance(choices, dict):
            raise ValueError('Invalid icon index')
        return choices

    def session_choices(self):
        """Read only committed demand. Do not recover menu transactions or decode images at login."""
        with self._directory(blocking=False) as fd:
            if fd is None:
                return {}, False
            selected = {}
            for key, record in self._read_index(fd).items():
                if key != '_menu_pending' and isinstance(record, dict):
                    try:
                        selected[key] = IconChoice(**record).digest
                    except (TypeError, ValueError):
                        continue
            if selected:
                return selected, True
            with os.scandir(fd) as entries:
                for entry in entries:
                    if re.fullmatch(r'\.window-[a-f0-9]{64}\.json', entry.name):
                        try:
                            data = json.loads(_read(fd, entry.name, 65536))
                            key = data['key'].encode()
                            if entry.name == '.window-' + sha256(key).hexdigest() + '.json':
                                return {}, True
                        except (OSError, KeyError, TypeError, ValueError, AttributeError, RecursionError):
                            continue
            return {}, False

    def needs_session(self):
        return self.session_choices()[1]

    def _index(self, fd):
        choices = self._read_index(fd)
        if '_menu_pending' in choices:
            # Upgrade a reader's lock and re-read in case another worker recovered first.
            fcntl.flock(fd, fcntl.LOCK_EX)
            choices = self._read_index(fd)
            if '_menu_pending' in choices:
                try:
                    menu_files.recover(choices)
                except menu_files.FileConflict:
                    # Preserve the evidence and both PNGs. An unrelated application
                    # must not lose access to its choice because of a foreign file.
                    pending = choices.pop('_menu_pending')
                    conflict = '.menu-conflict-' + uuid4().hex + '.json'
                    _write(fd, conflict, json.dumps(pending).encode())
                    os.fsync(fd)
                    logging.getLogger(__name__).warning('Menu recovery conflict retained in %s', conflict)
                except (KeyError, TypeError) as error:
                    raise MenuError() from error
                self._publish(fd, choices)
        return choices

    @staticmethod
    def _publish(fd, choices):
        data = json.dumps(choices, sort_keys=True).encode()
        if len(data) > _INDEX_LIMIT:
            raise ValueError('Icon index too large')
        _write(fd, _INDEX, data, replace=True)
        os.fsync(fd)

    def load(self, key):
        with self._directory() as fd:
            record = self._index(fd).get(key)
            if record is None:
                return None, None
            try:
                choice = IconChoice(**record)
            except TypeError as error:
                raise ValueError('Invalid icon metadata') from error
            data = _read(fd, choice.filename, MAX_LOCAL_BYTES)
        if sha256(data).hexdigest() != choice.digest or not data.startswith(b'\x89PNG\r\n\x1a\n'):
            raise ValueError('Damaged icon copy')
        image = decode(data)
        if image is None:
            raise ValueError('Invalid icon copy')
        return choice, image

    def save(self, key, image, source, location, **options):
        data = _encode(image)
        choice = IconChoice(source, location, sha256(data).hexdigest())
        return self._change(key, choice, data, **options)

    def set_menu(self, key, **options):
        return self._change(key, None, None, keep=True, **options)

    def reset(self, key, **options):
        self._change(key, None, None, **options)

    def _change(self, key, choice, data, *, model=None, menu=None, expected=None, approved=None,
                keep=False, check_previous=False, allow_detach=False):
        if not key or key == "_menu_pending":
            raise ValueError('Missing installation identity')
        linked = bool(menu or (expected and expected.menu))
        if linked and model is None:
            raise MenuError()
        with (menu_icons.installation_lock(model, linked) as managed,
              self._directory(write=True, create=data is not None) as fd):
            choices = self._index(fd)
            old = IconChoice(**choices[key]) if key in choices else None
            if model is not None and icon_key(model) != key:
                raise MenuError()
            if (check_previous or linked or (old and old.menu)) and (old != expected or model is None):
                raise MenuError()
            if keep:
                if not old:
                    raise MenuError()
                choice = old
            if data is not None:
                try:
                    _write(fd, choice.filename, data)
                except FileExistsError:
                    if _read(fd, choice.filename, MAX_LOCAL_BYTES) != data:
                        raise ValueError('Conflicting icon copy')
            if linked:
                try:
                    return menu_icons.change(self, fd, choices, key, model, old, choice, menu, approved, managed)
                except ExternalEdit as error:
                    if not allow_detach:
                        raise
                    # Do not claim or prune the edited entry or its PNG. A personal
                    # reset or replacement remains possible without touching either.
                    if choice:
                        choices[key] = asdict(replace(choice, menu=None))
                    else:
                        del choices[key]
                    self._publish(fd, choices)
                    error.personal_saved = True
                    raise
            if choice:
                choices[key] = asdict(choice)
            elif old:
                del choices[key]
            else:
                return
            self._publish(fd, choices)
        return choice

    @contextmanager
    def relocate(self, moves):
        """Keep registry and icon keys together across a bin directory migration."""
        with self._directory(write=True) as fd:
            original = self._index(fd)
            updated = original.copy()
            for old, new in moves.items():
                if old and new and old != new:
                    if new in updated:
                        raise ValueError('Conflicting application icon at destination')
                    if old in original:
                        updated[new] = updated.pop(old)
            if updated != original:
                self._publish(fd, updated)
            try:
                yield
            except BaseException:
                if updated != original:
                    self._publish(fd, original)
                raise
