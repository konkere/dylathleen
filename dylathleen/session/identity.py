"""Proofs about one XRes client. Never use a title, WM_CLASS or a client-supplied PID."""
import os
import re
from dataclasses import dataclass
from pathlib import Path

from dylathleen.commons.window_probe import local_display


def inode(path):
    info = path.stat()
    return info.st_dev, info.st_ino


def stamp(path):
    # Compare before reading metadata and after installing inotify watches.
    try:
        info = (path.parent if path.name == '*' else path).lstat()
        return [info.st_dev, info.st_ino, info.st_ctime_ns]
    except OSError:
        return None


def start(proc):
    # comm can contain spaces and parentheses. Field 22 follows the final ')'.
    return int((proc / 'stat').read_bytes().rpartition(b')')[2].split()[19])


def client(proc):
    if proc.stat().st_uid != os.geteuid():
        raise PermissionError()
    uid = next(line for line in (proc / 'status').read_bytes().splitlines() if line.startswith(b'Uid:'))
    if list(map(int, uid.split()[1:])) != [os.geteuid()] * 4:
        raise PermissionError()
    return start(proc), os.readlink(proc / 'exe'), inode(proc / 'exe')


def same_session(proc):
    # A user manager may have no audit session. A conflicting concrete ID
    # or a different X display always invalidates a match.
    here = Path('/proc/self/sessionid').read_bytes().strip()
    there = (proc / 'sessionid').read_bytes().strip()
    if b'4294967295' not in (here, there) and here != there:
        return False
    with (proc / 'environ').open('rb') as stream:
        data = stream.read(131073)
    if len(data) > 131072:
        return False
    env = {}
    for item in data.split(b'\0'):
        name, _, value = item.partition(b'=')
        if name in (b'DISPLAY', b'XDG_SESSION_ID'):
            if name in env:
                return False
            env[name] = value
    display = local_display(os.environb.get(b'DISPLAY'))
    session = os.environb.get(b'XDG_SESSION_ID')
    return bool(display and local_display(env.get(b'DISPLAY')) == display
                and (not session or env.get(b'XDG_SESSION_ID', session) == session))


def appdir(proc, binary, image):
    # A mount name, APPDIR and APPIMAGE are all controlled by the app.
    # Require a live FUSE mount and the backing image as the runtime parent.
    mount = next((p for p in binary.parents if p.name.startswith('.mount_')), None)
    if mount is None or not binary.samefile(proc / 'exe'):
        return False
    pid = int((proc / 'stat').read_bytes().rpartition(b')')[2].split()[1])
    parent = proc.parent / str(pid)
    if parent.stat().st_uid != os.geteuid() or not (parent / 'exe').samefile(image):
        return False
    with (proc / 'mountinfo').open('rb') as stream:
        for line in stream:
            fields, _, fs = line.partition(b' - ')
            if fs.startswith((b'fuse.', b'fuse ')) and fields.split()[4] == os.fsencode(mount):
                return mount.samefile(proc / 'root' / mount.relative_to('/'))
    return False


@dataclass(frozen=True)
class Installation:
    kind: str
    key: str
    path: str
    device: int
    number: int
    link: str = ''
    instance: str = ''
    parallel: bool = False

    def owns(self, proc, binary, executable):
        root = Path(self.path)
        identity = self.device, self.number
        if self.kind == 'flatpak':
            if not binary.is_relative_to('/app') or inode(proc / 'root/app') != identity:
                return False
            relative = binary.relative_to('/app')
        elif self.kind == 'snap':
            if not binary.is_relative_to(root) or not root.samefile(proc / 'root' / root.relative_to('/')):
                return False
            try:
                profile = (proc / 'attr/current').read_text().strip()
            except OSError:
                profile = ''
            if self.parallel or profile.startswith('snap.'):
                if not re.fullmatch(r'snap\.' + re.escape(self.instance) + r'\.[a-zA-Z0-9-]+ \(enforce\)', profile):
                    return False
            relative = binary.relative_to(root)
        else:
            mounted = self.kind == 'AppImage' and appdir(proc, binary, root)
            if not mounted and (identity != executable or binary != root):
                return False
            return root.stat().st_nlink == 1 and inode(root) == identity and not root.is_symlink()
        file = root / relative
        return (Path(self.link).resolve(strict=True) == root and inode(root) == identity
                and file.resolve(strict=True) == file and inode(file) == executable)


def identify(pid, installations, choices, *, proc_root=Path('/proc')):
    proc = proc_root / str(pid)
    try:
        before = client(proc)
        ticks, name, executable = before
        binary = Path(name)
        if not binary.is_absolute() or name.endswith(' (deleted)') or '..' in binary.parts:
            return 'executable', None
        matches = []
        for candidate in installations:
            try:
                if candidate.owns(proc, binary, executable):
                    matches.append(candidate.key)
            except (OSError, RuntimeError, ValueError, IndexError):
                continue
        if len(matches) != 1:
            return ('ambiguous' if matches else 'unmatched'), None
        if matches[0] not in choices:
            return 'unselected', None
        if not same_session(proc):
            return 'session', None
        if client(proc) != before:
            return 'changed', None
        return 'eligible', dict(pid=pid, start=ticks, key=matches[0], digest=choices[matches[0]])
    except (OSError, ValueError, IndexError, StopIteration):
        return 'process', None
