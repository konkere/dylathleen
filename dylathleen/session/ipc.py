"""Small fixed-command protocol on a local Linux socket. No caller-supplied paths."""
import fcntl
import json
import logging
import os
import socket
import stat
import struct
import sys
from hashlib import sha256
from pathlib import Path

from PyQt5.QtCore import QFileSystemWatcher, QProcess, QSocketNotifier, QTimer

from dylathleen.commons.window_probe import local_display
from dylathleen.view.core.profile import get_profile


def identity(env):
    display = local_display(env.get(b'DISPLAY'))
    if not display:
        raise ValueError('Expected a local X display')
    home = env[b'HOME']
    return (home, env.get(b'XDG_DATA_HOME') or home + b'/.local/share',
            env.get(b'XDG_CONFIG_HOME') or home + b'/.config', env.get(b'XDG_DATA_DIRS'),
            env.get(b'XDG_SESSION_ID'), display)


def digest(*parts):
    return sha256(repr(parts).encode()).hexdigest()[:24]


def private(path):
    if not path.is_absolute():
        raise ValueError('Invalid runtime directory')
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise ValueError('Unsafe runtime directory')
    return path


class Scope:
    def __init__(self):
        self.identity = identity(os.environb)
        self.runtime = private(Path(os.getenv('XDG_RUNTIME_DIR') or f'/run/user/{os.getuid()}'))
        profile = get_profile()
        self.directory = self.runtime / ('dl-' + digest(profile.config_dir, profile.cache_dir))
        self.directory.mkdir(mode=0o700, exist_ok=True)
        private(self.directory)
        self.key = digest(os.geteuid(), self.directory, self.identity)
        self.address = b'\0dylathleen-' + self.key.encode()

    def lock(self, name):
        fd = os.open(self.directory / f'{self.key}.{name}', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        handle = os.fdopen(fd, 'r+')
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return handle
        except BlockingIOError:
            handle.close()
            return None

    def matches(self, peer):
        pid, uid, _ = struct.unpack('3i', peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        if uid != os.geteuid():
            return False
        try:
            data = Path(f'/proc/{pid}/environ').read_bytes()
            return self.identity == identity(dict(item.split(b'=', 1) for item in data.split(b'\0') if b'=' in item))
        except (ValueError, KeyError, OSError):
            return False

    def connect(self, command):
        client = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        try:
            client.settimeout(0.025)
            client.connect(self.address)
            if not self.matches(client):
                raise PermissionError('Foreign session')
            client.send(command)
            return client
        except OSError:
            client.close()
            raise


def active_update_directory():
    """Ask the existing owner from a worker thread. Never activate a session or change its policy."""
    if (get_profile().preview or '--offline' in sys.argv or os.getenv('XDG_SESSION_TYPE', 'x11') != 'x11'
            or not local_display(os.environb.get(b'DISPLAY'))):
        return
    try:
        scope = Scope()
        with scope.connect(b'status') as peer:
            peer.settimeout(0.5)
            state = json.loads(peer.recv(65536))
            if isinstance(state, dict) and state.get('checks') is True:
                return scope.directory
    except (OSError, ValueError, KeyError, RecursionError):
        return


def launch(name, *args, separate_scope=False):
    executable = Path(sys.argv[0]).absolute().with_name(name)
    if not os.access(executable, os.X_OK):
        return False
    if separate_scope:
        # Keep the presentation and windows launched from it outside the
        # service cgroup. Restarting the owner must not kill GUI processes.
        from dylathleen.session.recovery import RUN
        return QProcess.startDetached(RUN, ['--user', '--scope', '--collect', '--quiet', '--',
                                            str(executable), *args])
    return QProcess.startDetached(str(executable), list(args))


def wake(reason, on_status=None):
    """Send a revision hint from Qt without waiting for an owner or a lock on the GUI thread."""
    if (get_profile().preview or not local_display(os.environb.get(b'DISPLAY'))
            or os.getenv('XDG_SESSION_TYPE', 'x11') != 'x11'):
        return
    try:
        scope = Scope()
    except (OSError, ValueError, KeyError):
        return
    offline = '--offline' in sys.argv
    command = b'icons' if reason == '--icons' or offline else b'reload'

    def request(attempt=0):
        try:
            client = scope.connect(command)
        except OSError:
            if not attempt and not launch('dylathleen-session', reason, *(['--offline'] if offline else [])):
                return
            if attempt < 4:
                QTimer.singleShot(100 << attempt, lambda: request(attempt + 1))
            return
        client.setblocking(False)
        reader = QSocketNotifier(client.fileno(), QSocketNotifier.Read)

        def finish():
            if client.fileno() < 0:
                return
            reader.setEnabled(False)
            reader.deleteLater()
            with client:
                try:
                    state = json.loads(client.recv(65536))
                except (OSError, ValueError):
                    logging.debug('No session reply')
                    return
            if on_status:
                on_status(state)

        reader.activated.connect(finish)
        QTimer.singleShot(1500, finish)

    request()


class Subscription:
    """Listen for a new owner without polling or overriding a deliberate stop."""
    def __init__(self, scope, tray, offline, automatic):
        self.scope = scope
        self.tray = tray
        self.command = b'offline' if offline else b'auto' if automatic else b'tray'
        self.client = None
        self.watcher = QFileSystemWatcher([str(scope.directory)], tray)
        self.watcher.directoryChanged.connect(lambda: self.connect())
        self.connect(activate=not automatic)

    def connect(self, activate=False):
        if self.client:
            return
        try:
            self.client = self.scope.connect(self.command)
        except OSError:
            # Only the initial user action can start an owner. A disconnect
            # might also be an explicit stop or a manager rate limit.
            if activate:
                launch('dylathleen-session', '--attach')
            return
        self.client.setblocking(False)
        self.listener = QSocketNotifier(self.client.fileno(), QSocketNotifier.Read, self.tray)
        self.listener.activated.connect(self.receive)

    def receive(self):
        try:
            data = self.client.recv(65536)
            if data:
                state = json.loads(data)
                self.tray.display_report(state)
                return
        except (ValueError, OSError):
            pass
        self.listener.setEnabled(False)
        self.listener.deleteLater()
        self.client.close()
        self.client = None
        self.connect()

    def check(self):
        if self.client and self.command != b'offline':
            try:
                self.client.send(b'check')
            except OSError:
                pass
