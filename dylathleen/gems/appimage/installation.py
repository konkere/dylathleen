"""Move managed AppImage directories and their integration as a single transaction."""
import ctypes
import fcntl
import json
import logging
import os
import re
import shutil
import stat
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from uuid import NAMESPACE_URL, uuid4, uuid5

from dylathleen.gems.appimage import artifact, replacement
from dylathleen.gems.appimage.sources import write_json
from dylathleen.gems.appimage.transport import SourceError
from dylathleen.gems.appimage.util import desktop_exec, desktop_string


class DestinationError(ValueError):
    def __init__(self, reason, path, **details):
        super().__init__(str(path))
        self.key = f'appimage.config.installation_dir.{reason}'
        self.details = {'path': path, **details}


def destination(value):
    try:
        path = Path(value.strip()).expanduser()
    except RuntimeError as error:
        raise DestinationError('invalid', value) from error
    if not path.is_absolute() or any(char in str(path) for char in '\x00\n\r=%'):
        raise DestinationError('invalid', value)
    try:
        return path.resolve()
    except RuntimeError as error:
        raise DestinationError('unresolved', path) from error
    except PermissionError as error:
        raise DestinationError('access', path) from error


@contextmanager
def configuration_lock(config_path):
    path = Path(config_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path.with_suffix('.lock'), os.O_CREAT | os.O_NOFOLLOW | os.O_RDONLY | os.O_NONBLOCK, 0o600)
    with os.fdopen(fd, 'rb') as lock:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o022:
            raise OSError('Unsafe AppImage configuration lock')
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield path.with_suffix('.move.json')


@contextmanager
def locked_root(config, default_root, desktop_dir):
    with configuration_lock(config.file_path) as journal:
        root = config.installation_root(default_root)
        with replacement.installation_lock(root, desktop_dir):
            recover(journal, root)
            yield root


def installation_id(path, saved_id):
    return saved_id or uuid5(NAMESPACE_URL, path.absolute().as_uri()).hex


def _is_appimage(path):
    try:
        if path.is_file() and not path.is_symlink():
            with path.open('rb') as stream:
                artifact.check_header(stream.read(64))
            return True
    except (OSError, SourceError):
        pass
    return False


def installed_image(live, symlink):
    if symlink:
        link = Path(symlink)
        target = link.resolve(strict=True)
        if (not link.is_symlink() or target.parent != live.resolve() or not target.is_file()
                or (target.suffix.lower() != '.appimage' and not _is_appimage(target))):
            raise ValueError(f'Unexpected AppImage symlink: {link}')
        return live / target.name
    images = [p for p in live.iterdir() if p.suffix.lower() == '.appimage'
              and p.is_file() and not p.is_symlink()]
    if len(images) != 1:
        raise ValueError(f'Cannot identify the installed AppImage in {live}')
    return images[0]


def tree_state(root):
    fingerprint = sha256()

    def fail(error):
        raise error

    for folder, dirs, files in os.walk(root, onerror=fail, followlinks=False):
        for name in sorted(dirs + files):
            path = Path(folder) / name
            info = path.lstat()
            if not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode)):
                raise ValueError(f'Unexpected file in AppImage installation: {path}')
            fingerprint.update(repr((str(path.relative_to(root)), info.st_ino, info.st_mode,
                                     info.st_size, info.st_mtime_ns, info.st_ctime_ns)).encode())
        dirs.sort()
    return fingerprint.hexdigest()


def move_without_overwrite(source, target):
    # Linux renameat2 preserves the no-overwrite guarantee even for empty directories.
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.renameat2(-100, os.fsencode(source), -100, os.fsencode(target), 1):
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), str(target))


def desktop_contents(content, path, old, new, image):
    old_exec = desktop_exec(old)[1:-1]
    new_exec = desktop_exec(new)[1:-1]
    image_exec = desktop_exec(image)
    main = re.search(r'^\[Desktop Entry\]\s*$([\s\S]*?)(?=^\[|\Z)', content, re.M)
    if not main or not re.search(r'^Exec\s*=\s*(?:' + re.escape(image_exec) + '|' + re.escape(str(image)) +
                                 r')(?:[ \t]|$)', main[1], re.M):
        raise ValueError(f'Desktop entry does not point to the installed AppImage: {path}')

    def rebase(match):
        key, value = match.groups()
        if key.strip().startswith(('Exec', 'TryExec')):
            if value.startswith('"' + old_exec + '/'):
                return key + '"' + new_exec + value[len(old_exec) + 1:]
            if value.startswith(str(image)) and value[len(str(image)):len(str(image)) + 1] in ('', ' ', '\t'):
                return key + desktop_exec(new / image.name) + value[len(str(image)):]
        else:
            prefix = desktop_string(old) + '/'
            if value == desktop_string(old):
                return key + desktop_string(new)
            if value.startswith(prefix):
                return key + desktop_string(new) + '/' + value[len(prefix):]
        return match[0]

    updated = re.sub(r'^((?:Exec|TryExec|Icon|Path)\s*=\s*)([^\n]+)', rebase, content, flags=re.M)
    return updated


def integration_value(path, symlink):
    if not os.path.lexists(path):
        return None
    info = path.lstat()
    if info.st_uid != os.geteuid() or not (stat.S_ISLNK(info.st_mode) if symlink else stat.S_ISREG(info.st_mode)):
        raise ValueError(f'Unexpected AppImage integration file: {path}')
    return os.readlink(path) if symlink else path.read_text()


def _write_integration(change, before, after):
    path = Path(change['path'])
    symlink = change['symlink']
    current = integration_value(path, symlink)
    if current == after:
        return
    if current != before:
        raise OSError(f'AppImage integration changed during the move: {path}')
    if symlink:
        if before is None:
            os.symlink(after, path)
        elif after is None:
            path.unlink()
        else:
            with TemporaryDirectory(dir=path.parent, prefix='.dylathleen-appimage-') as folder:
                staged = Path(folder) / 'link'
                staged.symlink_to(after)
                staged.replace(path)
    else:
        with NamedTemporaryFile('w', dir=path.parent, delete=False, encoding='utf-8') as stream:
            staged = Path(stream.name)
            try:
                os.fchmod(stream.fileno(), change['mode'])
                stream.write(after)
                stream.flush()
                if change.get('new_mark'):
                    from dylathleen.gems.appimage import menu
                    mark = change['new_mark'] if after == change['new'] else change['old_mark']
                    menu.attach(stream.fileno(), after.encode(), mark)
                os.fsync(stream.fileno())
                staged.replace(path)
            finally:
                staged.unlink(missing_ok=True)


def recover(journal, active_root):
    if not journal.exists():
        return
    data = json.loads(journal.read_text())
    source, target, work = map(Path, (data['source'], data['target'], data['work']))
    if (active_root not in (source, target) or work.parent != target
            or not work.name.startswith('.dylathleen-move-')
            or any(not entry['name'] or Path(entry['name']).name != entry['name'] or entry['name'].startswith('.')
                   for entry in data['entries'])):
        raise ValueError(f'Invalid AppImage move journal: {journal}')
    if active_root == target:
        for entry in data['entries']:
            old = source / entry['name']
            if old.exists():
                if old.is_symlink() or tree_state(old) != entry['state']:
                    logging.getLogger(__name__).warning('Preserving changed AppImage source at %s', old)
                else:
                    shutil.rmtree(old)
    elif data.get('prepared'):
        for change in reversed(data['integration']):
            _write_integration(change, change['new'], change['old'])
        for entry in data['entries']:
            final = target / entry['name']
            if final.is_dir() and not final.is_symlink() and final.stat().st_ino == entry['staged_inode']:
                shutil.rmtree(final)
    if work.is_dir():
        shutil.rmtree(work)
    journal.unlink()


def _copy_installation(old, staged, final):
    shutil.copytree(old, staged, symlinks=True)
    for folder, dirs, files in os.walk(staged, followlinks=False):
        for name in dirs + files:
            path = Path(folder) / name
            if not path.is_symlink():
                continue
            link = Path(os.readlink(path))
            if link.is_absolute():
                actual = link
            else:
                actual = Path(os.path.normpath(old / path.relative_to(staged).parent / link))
                if actual.is_relative_to(old):
                    continue
            if actual.is_relative_to(old):
                actual = final / actual.relative_to(old)
            if actual != link:
                path.unlink()
                path.symlink_to(actual)


def move(source, target, journal, entries, integration, commit, cancelled):
    """The configured directory is the commit point. Recovery rolls back earlier changes."""
    if target.is_relative_to(source.resolve()) or source.resolve().is_relative_to(target):
        raise DestinationError('overlap', target, source=source)
    try:
        try:
            target.mkdir(mode=0o755, parents=True, exist_ok=True)
        except (FileExistsError, NotADirectoryError) as error:
            raise DestinationError('type', target) from error
        info = target.lstat()
        if not stat.S_ISDIR(info.st_mode):
            raise DestinationError('type', target)
        if info.st_uid != os.geteuid():
            raise DestinationError('owner', target)
        if info.st_mode & 0o022:
            raise DestinationError('mode', target, mode=f'0{stat.S_IMODE(info.st_mode):03o}')
        if os.statvfs(target).f_flag & os.ST_NOEXEC:
            raise DestinationError('noexec', target)
    except PermissionError as error:
        raise DestinationError('access', target) from error
    for entry in entries:
        final = target / entry['name']
        if os.path.lexists(final):
            raise FileExistsError(f'AppImage destination already exists: {final}')
    work = target / f'.dylathleen-move-{uuid4().hex}'
    data = {'source': str(source), 'target': str(target), 'work': str(work),
            'entries': entries, 'integration': integration}
    write_json(journal, data)
    try:
        work.mkdir(mode=0o700)
        for entry in entries:
            if cancelled():
                raise OSError('AppImage move cancelled')
            name = entry['name']
            staged = work / name
            old = source / name
            entry['state'] = tree_state(old)
            _copy_installation(old, staged, target / name)
            write_json(staged / 'data.json', entry['metadata'])
            entry['staged_inode'] = staged.stat().st_ino
        data['prepared'] = True
        write_json(journal, data)
        for entry in entries:
            name = entry['name']
            move_without_overwrite(work / name, target / name)
        for change in integration:
            _write_integration(change, change['old'], change['new'])
        if cancelled() or any(tree_state(source / entry['name']) != entry['state'] for entry in entries):
            raise OSError('AppImage installation changed or the move was cancelled.')
        commit()
    except BaseException:
        recover(journal, source)
        raise
    try:
        recover(journal, target)
    except (OSError, ValueError):
        logging.getLogger(__name__).exception('Deferred AppImage move cleanup')
