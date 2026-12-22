"""Publish a user desktop entry and reconcile an interrupted switch by inode and contents."""
import ctypes
import errno
import json
import os
import re
import stat
from contextlib import contextmanager, ExitStack
from hashlib import sha256
from uuid import uuid4

from dylathleen.commons.menu_entries import desktop_name, directories, LIMIT, MenuError
from dylathleen.commons.icons import MAX_LOCAL_BYTES

MARK = 'user.dylathleen.menu.v1'


class FileConflict(MenuError):
    """The object at a journalled path cannot be identified as ours."""


@contextmanager
def applications(create=False):
    # Hold the directory itself, not a path that can be redirected after validation.
    root = directories()[0]
    flags = os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW
    with ExitStack() as stack:
        fd = os.open('/', flags)
        stack.callback(os.close, fd)
        private = False
        system_uid = os.fstat(fd).st_uid
        for i, part in enumerate(root.parts[1:], 2):
            if create and i == len(root.parts):
                try:
                    os.mkdir(part, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass
            fd = os.open(part, flags, dir_fd=fd)
            stack.callback(os.close, fd)
            info = os.fstat(fd)
            if info.st_uid not in (system_uid, os.geteuid()):
                raise MenuError()
            if info.st_uid == os.geteuid() and not info.st_mode & 0o077:
                private = True
            if not private and info.st_mode & 0o002 and not info.st_mode & stat.S_ISVTX:
                raise MenuError()
        if info.st_uid != os.geteuid() or os.geteuid() == 0:
            raise MenuError()
        yield fd


def stamp(info, data):
    return [info.st_dev, info.st_ino, info.st_uid, info.st_mode, info.st_nlink, info.st_mtime_ns,
            sha256(data).hexdigest()]


def read_at(fd, name, limit=LIMIT):
    try:
        handle = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=fd)
    except FileNotFoundError:
        return None, None
    except OSError as error:
        if error.errno == errno.ELOOP:
            raise FileConflict() from error
        raise
    if not stat.S_ISREG(os.fstat(handle).st_mode):
        os.close(handle)
        raise FileConflict()
    with os.fdopen(handle, 'rb') as stream:
        info = os.fstat(handle)
        if (info.st_uid != os.geteuid() or info.st_nlink != 1
                or info.st_mode & 0o7002 or not 0 < info.st_size <= limit):
            raise FileConflict()
        data = stream.read(info.st_size + 1)
        if len(data) != info.st_size or stamp(info, data) != stamp(os.fstat(handle), data):
            raise MenuError()
        return stamp(info, data), data


def png_stamp(fd, choice):
    identity, data = read_at(fd, choice.filename, MAX_LOCAL_BYTES)
    if not identity or identity[-1] != choice.digest or not data.startswith(b'\x89PNG\r\n\x1a\n'):
        raise MenuError()
    return identity


def _rename(fd, old, new, exchange=False):
    # Linux RENAME_NOREPLACE for a free path, RENAME_EXCHANGE to retain the displaced file.
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.renameat2(fd, os.fsencode(old), fd, os.fsencode(new), 2 if exchange else 1):
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err), new)


def mark(handle, identity, token, extra=None):
    value = json.dumps(dict(identity=identity, token=token, **(extra or {}))).encode()
    try:
        os.setxattr(handle, MARK, value)
    except OSError as error:
        if extra or error.errno not in (errno.ENOTSUP, errno.EPERM):
            raise
        return False
    return True


def marker(handle):
    try:
        value = json.loads(os.getxattr(handle, MARK))
        if not isinstance(value, dict):
            raise MenuError()
        return value
    except OSError as error:
        if error.errno not in (errno.ENODATA, errno.ENOTSUP):
            raise


def verify(fd, name, menu):
    identity, data = read_at(fd, name)
    if not identity:
        raise MenuError()
    if menu.get('marked'):
        handle = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        try:
            value = marker(handle)
            if not value or value.get('token') != menu['revision'] or value.get('identity') != identity:
                raise MenuError()
        finally:
            os.close(handle)
    if not menu.get('managed') and identity != menu['file']:
        raise MenuError()
    return identity, data


def recover(index):
    """The desktop rename is the commit point. Never replay a write over an unknown file."""
    pending = index['_menu_pending']
    name = desktop_name(pending['name'])
    temporary = pending['temporary']
    if (not re.fullmatch(r'\.dylathleen-menu-[a-f0-9]{32}', temporary)
            or pending['folder'] != str(directories()[0])):
        raise MenuError()
    with applications() as fd:
        actual, _ = read_at(fd, name)
        if actual == pending['after']:
            key = pending['key']
            if pending['choice'] is None:
                index.pop(key, None)
            else:
                index[key] = pending['choice']
            disposable = pending['before']
        elif actual == pending['before']:
            disposable = pending['after']
        else:
            raise FileConflict()
        if disposable:
            remaining = read_at(fd, temporary)[0]
            if remaining and remaining != disposable:
                raise FileConflict()
            if remaining:
                os.unlink(temporary, dir_fd=fd)
        os.fsync(fd)
    del index['_menu_pending']


def switch(fd, name, before, content, record, begin, check, *, extra=None, folder=None):
    """Prepare a verified file, journal both outcomes, then switch the public name."""
    temporary = '.dylathleen-menu-' + uuid4().hex
    after = None
    if content is not None:
        handle = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=fd)
        try:
            with os.fdopen(handle, 'wb') as stream:
                stream.write(content)
                stream.flush()
                if before:
                    os.fchmod(handle, stat.S_IMODE(before[3]))
                after = stamp(os.fstat(handle), content)
                if record:
                    record['file'] = after
                    record['marked'] = mark(handle, after, record['revision'], extra)
                os.fsync(handle)
            os.fsync(fd)
        except BaseException:
            os.unlink(temporary, dir_fd=fd)
            raise
    try:
        check()
        if read_at(fd, name)[0] != before:
            raise MenuError()
        begin(dict(name=name, temporary=temporary, before=before, after=after, folder=str(folder or directories()[0])))
    except BaseException:
        if after and read_at(fd, temporary)[0] == after:
            os.unlink(temporary, dir_fd=fd)
        raise
    if after is None:
        _rename(fd, name, temporary)
    else:
        _rename(fd, temporary, name, exchange=before is not None)
    if before:
        try:
            if read_at(fd, temporary)[0] != before:
                raise MenuError()
        except (OSError, ValueError):
            if read_at(fd, name)[0] == after:
                _rename(fd, temporary, name, exchange=after is not None)
            raise
    os.fsync(fd)
