"""Install and track generated commands without claiming pre-existing files."""
import errno
import fcntl
import hashlib
import json
import os
import re
import shlex
import stat
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

SYSTEM_BIN = Path('/usr/local/bin')
SYSTEM_PATH = tuple(Path(p) for p in ('/usr/local/bin', '/usr/local/sbin', '/usr/bin', '/usr/sbin', '/bin', '/sbin'))
ATTRIBUTE = 'user.dylathleen.launcher.v1'
COMMAND = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}')
TOKEN = re.compile(r'[0-9a-f]{32}')
SHELL_WORDS = frozenset('alias bg break case cd command continue do done elif else esac eval exec exit export false '
                        'fc fg fi for function getopts hash if in jobs kill local printf pwd read readonly return '
                        'select set shift test then time times trap true type ulimit umask unalias unset until '
                        'wait while'.split())


class LauncherError(OSError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def command_name(value):
    if not COMMAND.fullmatch(value) or value in SHELL_WORDS:
        raise LauncherError('invalid_name')
    return value


def launcher_script(command, ssh_command=None):
    lines = ['#!/bin/sh']
    if ssh_command:
        lines.extend(('if [ -n "${SSH_CONNECTION:-}" ] && [ -n "${DISPLAY:-}" ]; then',
                      f'    exec {shlex.join(ssh_command)} "$@"', 'fi'))
    lines.extend((f'exec {shlex.join(command)} "$@"', ''))
    return '\n'.join(lines)


def collision(name, directories, exception=None):
    return next((path for directory in directories if (path := directory / name) != exception
                 and os.path.lexists(path)), None)


@dataclass(frozen=True)
class Launcher:
    name: str
    revision: str
    creator: int
    target: str
    ssh: bool
    intact: bool
    contents: str


class LauncherStore:
    def __init__(self, path, owner, trusted_from):
        self.path = path
        self.owner = owner
        self.trusted_from = trusted_from

    @classmethod
    def user(cls):
        home = Path.home().resolve()
        return cls(home / '.local/bin', os.geteuid(), home)

    @classmethod
    def system(cls):
        return cls(SYSTEM_BIN, 0, Path('/'))

    @contextmanager
    def directory(self, create=False, mutate=False):
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        with ExitStack() as stack:
            fd = os.open('/', flags)
            stack.callback(os.close, fd)
            current = Path('/')
            private_home = False
            for part in self.path.parts[1:]:
                current /= part
                try:
                    child = os.open(part, flags, dir_fd=fd)
                except FileNotFoundError:
                    if not create or not current.is_relative_to(self.trusted_from) or current == self.trusted_from:
                        raise
                    try:
                        os.mkdir(part, mode=0o755, dir_fd=fd)
                    except FileExistsError:
                        pass
                    child = os.open(part, flags, dir_fd=fd)
                except NotADirectoryError as error:
                    raise LauncherError('unsafe_directory') from error
                stack.callback(os.close, child)
                info = os.fstat(child)
                if mutate and current.is_relative_to(self.trusted_from):
                    if (info.st_uid != self.owner or not private_home and info.st_mode & 0o022
                            or current == self.path and info.st_mode & 0o002):
                        raise LauncherError('unsafe_directory')
                    # A directory inaccessible to other users also protects a conventional 0775 bin below it.
                    private_home |= self.trusted_from != Path('/') and not bool(info.st_mode & 0o011)
                fd = child
            fcntl.flock(fd, fcntl.LOCK_EX if mutate else fcntl.LOCK_SH)
            yield fd

    @staticmethod
    def _stat(fd, name):
        try:
            return os.stat(name, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            return None

    def _read(self, fd, name):
        before = self._stat(fd, name)
        if not before or not stat.S_ISREG(before.st_mode) or before.st_uid != self.owner:
            return None
        try:
            with os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd), 'rb') as stream:
                info = os.fstat(stream.fileno())
                if (info.st_dev, info.st_ino) != (before.st_dev, before.st_ino):
                    return None
                data = json.loads(os.getxattr(stream.fileno(), ATTRIBUTE))
                if (data['name'] != name or data['inode'] != info.st_ino or not TOKEN.fullmatch(data['revision'])
                        or type(data['creator']) is not int or not isinstance(data['target'], str)
                        or type(data['ssh']) is not bool):
                    return None
                contents = stream.read(4097) if info.st_size <= 4096 else b''
                intact = (stat.S_IMODE(info.st_mode) == 0o755 and info.st_nlink == 1 and
                          0 < len(contents) <= 4096 and hashlib.sha256(contents).hexdigest() == data['sha256'])
                return Launcher(name, data['revision'], data['creator'], data['target'], data['ssh'], intact,
                                contents.decode('utf-8', errors='replace') if len(contents) <= 4096 else '')
        except OSError as error:
            if error.errno not in (errno.ENOENT, errno.ELOOP, errno.ENODATA, errno.EACCES, errno.EOPNOTSUPP):
                raise
        except (ValueError, KeyError, TypeError):
            pass

    def _matching(self, fd, target, creator):
        for name in sorted(os.listdir(fd)):
            if COMMAND.fullmatch(name):
                record = self._read(fd, name)
                if record and record.target == target and (creator is None or creator == record.creator):
                    yield record

    def list(self, target, creator):
        try:
            with self.directory() as fd:
                return list(self._matching(fd, target, creator))
        except FileNotFoundError:
            return []

    def _expect(self, fd, name, revision, target, creator):
        record = self._read(fd, name)
        if not record or (record.revision, record.target, record.creator) != (revision, target, creator):
            raise LauncherError('changed')
        if not record.intact:
            raise LauncherError('modified')

    def save(self, name, target, creator, ssh, contents, previous='', revision='', protected=SYSTEM_PATH):
        command_name(name)
        if previous:
            command_name(previous)
        contents = contents.encode('utf-8')
        if not contents or len(contents) > 4096:
            raise LauncherError('invalid_target')
        with self.directory(create=not previous, mutate=True) as fd:
            if previous:
                self._expect(fd, previous, revision, target, creator)
            same_name = name == previous
            if (not same_name and self._stat(fd, name)) or collision(name, protected, self.path / name):
                raise LauncherError('collision')
            temporary = '.dylathleen-launcher-' + uuid4().hex
            descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=fd)
            try:
                with os.fdopen(descriptor, 'wb') as stream:
                    stream.write(contents)
                    stream.flush()
                    data = {'name': name, 'inode': os.fstat(stream.fileno()).st_ino, 'revision': uuid4().hex,
                            'target': target, 'creator': creator, 'ssh': ssh,
                            'sha256': hashlib.sha256(contents).hexdigest()}
                    os.setxattr(stream.fileno(), ATTRIBUTE, json.dumps(data).encode('utf-8'), os.XATTR_CREATE)
                    os.fchmod(stream.fileno(), 0o755)
                    os.fsync(stream.fileno())
                if previous:
                    self._expect(fd, previous, revision, target, creator)
                if same_name:
                    os.replace(temporary, name, src_dir_fd=fd, dst_dir_fd=fd)
                else:
                    try:
                        os.link(temporary, name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
                    except FileExistsError as error:
                        raise LauncherError('collision') from error
                    if previous:
                        try:
                            os.unlink(previous, dir_fd=fd)
                        except OSError:
                            os.unlink(name, dir_fd=fd)
                            raise
            finally:
                if self._stat(fd, temporary):
                    os.unlink(temporary, dir_fd=fd)

    def remove(self, name, revision, target, creator):
        command_name(name)
        with self.directory(mutate=True) as fd:
            self._expect(fd, name, revision, target, creator)
            os.unlink(name, dir_fd=fd)

    def prune(self, target, creator):
        try:
            with self.directory(mutate=True) as fd:
                for record in self._matching(fd, target, creator):
                    if record.intact:
                        self._expect(fd, record.name, record.revision, target, record.creator)
                        os.unlink(record.name, dir_fd=fd)
        except FileNotFoundError:
            pass
