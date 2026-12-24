"""Proofs about one XRes client. Never use a title, WM_CLASS or a client-supplied PID."""
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path

from dylathleen.commons.window_probe import local_display

X_SOCKETS = Path('/tmp/.X11-unix')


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


def same_display(proc, display, other, flatpak):
    if not display or not other:
        return False
    if display == other:
        return True
    # Flatpak bind-mounts the host X socket under a different display number.
    host, _, screen = display.partition(b'.')
    guest, _, other_screen = other.partition(b'.')
    if not flatpak or screen != other_screen:
        return False
    try:
        local = (X_SOCKETS / ('X' + host[1:].decode())).lstat()
        remote = (proc / 'root/tmp/.X11-unix' / ('X' + guest[1:].decode())).lstat()
    except OSError:
        return False
    return stat.S_ISSOCK(local.st_mode) and os.path.samestat(local, remote)


def environment(proc, names):
    with (proc / 'environ').open('rb') as stream:
        data = stream.read(131073)
    if len(data) > 131072:
        return {}
    env = {}
    for item in data.split(b'\0'):
        name, _, value = item.partition(b'=')
        if name in names:
            if name in env:
                return {}
            env[name] = value
    return env


def same_session(proc, flatpak=False):
    # A user manager may have no audit session. A conflicting concrete ID
    # or a different X display always invalidates a match.
    here = Path('/proc/self/sessionid').read_bytes().strip()
    there = (proc / 'sessionid').read_bytes().strip()
    if b'4294967295' not in (here, there) and here != there:
        return False
    env = environment(proc, (b'DISPLAY', b'XDG_SESSION_ID'))
    display = local_display(os.environb.get(b'DISPLAY'))
    session = os.environb.get(b'XDG_SESSION_ID')
    return bool(same_display(proc, display, local_display(env.get(b'DISPLAY')), flatpak)
                and (not session or env.get(b'XDG_SESSION_ID', session) == session))


def runtime_fds(proc):
    # Only examine descriptors of the AppRun client and matching image runtimes.
    with os.scandir(proc / 'fd') as entries:
        for index, entry in enumerate(entries):
            if index >= 64:
                break
            try:
                yield os.readlink(entry.path), Path(entry.path)
            except FileNotFoundError:
                continue


def detached_runtime(launcher, mount, image):
    # Type 2 may daemonize the FUSE server and exec AppRun. The launcher
    # retains an open mount root (fd 1023) and a pipe to that server.
    before = client(launcher)
    if (not Path(before[1]).is_relative_to(mount) or before[2][0] != mount.stat().st_dev
            or not mount.samefile(launcher / 'fd/1023')):
        return False
    expected = {b'APPIMAGE': os.fsencode(image), b'APPDIR': os.fsencode(mount)}
    if environment(launcher, expected) != expected:
        return False
    pipes = {path for path, _ in runtime_fds(launcher) if path.startswith('pipe:[')}
    if not pipes:
        return False
    # No parent PID links a daemonized server to its launcher. Bound discovery
    # and never read unrelated environments or trust a cached PID.
    with os.scandir(launcher.parent) as entries:
        for index, entry in enumerate(entries):
            if index >= 8192:
                break
            if not entry.name.isdecimal():
                continue
            try:
                if entry.stat().st_uid != os.geteuid() or os.readlink(entry.path + '/exe') != str(image):
                    continue
                server = Path(entry.path)
                proof = client(server)
                fds = dict(runtime_fds(server))
                if (proof[2] == inode(image) and '/dev/fuse' in fds and str(image) in fds
                        and fds[str(image)].samefile(image) and pipes.intersection(fds) and client(server) == proof):
                    return client(launcher) == before and mount.samefile(launcher / 'fd/1023')
            except (OSError, ValueError, IndexError, StopIteration):
                continue
    return False


def appdir(proc, binary, image):
    mount = next((p for p in binary.parents if p.name.startswith('.mount_')), None)
    if mount is None or not binary.samefile(proc / 'exe'):
        return False
    pid = int((proc / 'stat').read_bytes().rpartition(b')')[2].split()[1])
    parent = proc.parent / str(pid)
    with (proc / 'mountinfo').open('rb') as stream:
        for line in stream:
            fields, _, fs = line.partition(b' - ')
            if fs.startswith((b'fuse.', b'fuse ')) and fields.split()[4] == os.fsencode(mount):
                if (not mount.samefile(proc / 'root' / mount.relative_to('/'))
                        or binary.stat().st_dev != mount.stat().st_dev):
                    return False
                if (proc / 'fd/1023').exists():
                    return detached_runtime(proc, mount, image)
                if parent.stat().st_uid == os.geteuid() and (parent / 'exe').samefile(image):
                    return True
                # Some AppRun wrappers keep the runtime descriptors while a
                # child on the same mount owns the X connection.
                return detached_runtime(parent, mount, image)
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
            if not binary.is_relative_to(root):
                return False
            visible = proc / 'root' / root.relative_to('/')
            relative = binary.relative_to(root)
            if inode(visible / relative) != executable:
                return False
            try:
                profile = (proc / 'attr/current').read_text().strip()
            except OSError:
                profile = ''
            # snap-update-ns can overlay the revision directory with tmpfs.
            # Require confinement as well as the exact binary in both views.
            if self.parallel or profile.startswith('snap.') or not root.samefile(visible):
                if not re.fullmatch(r'snap\.' + re.escape(self.instance) + r'\.[a-zA-Z0-9-]+ \(enforce\)', profile):
                    return False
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
                    matches.append(candidate)
            except (OSError, RuntimeError, ValueError, IndexError, StopIteration):
                continue
        if len(matches) != 1:
            return ('ambiguous' if matches else 'unmatched'), None
        match = matches[0]
        if match.key not in choices:
            return 'unselected', None
        if not same_session(proc, match.kind == 'flatpak'):
            return 'session', None
        if client(proc) != before:
            return 'changed', None
        return 'eligible', dict(pid=pid, start=ticks, key=match.key, digest=choices[match.key])
    except (OSError, ValueError, IndexError, StopIteration):
        return 'process', None
