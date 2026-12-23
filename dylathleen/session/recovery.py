"""Start one supervised X11 owner. Never change the shared user manager environment."""
import json
import logging
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4

RUN = '/usr/bin/systemd-run'
BURST = 4
WINDOW = 60
DELAY = 1
# A user manager can serve multiple displays and may have inherited another login's values.
SESSION_ENV = (
    'HOME', 'PATH', 'DISPLAY', 'XAUTHORITY', 'DBUS_SESSION_BUS_ADDRESS', 'DBUS_SYSTEM_BUS_ADDRESS',
    'XDG_RUNTIME_DIR', 'XDG_SESSION_ID', 'XDG_SESSION_TYPE', 'XDG_SESSION_DESKTOP', 'XDG_CURRENT_DESKTOP',
    'XDG_DATA_HOME', 'XDG_DATA_DIRS', 'XDG_CONFIG_HOME', 'XDG_CONFIG_DIRS', 'XDG_CACHE_HOME',
    'FLATPAK_USER_DIR', 'FLATPAK_SYSTEM_DIR', 'BIN_CONFIG',
    'LANG', 'LANGUAGE', 'LC_ALL', 'LC_MESSAGES', 'LC_CTYPE', 'QT_QPA_PLATFORM',
)
LOG = logging.getLogger(__name__)


def unit(scope):
    return f'dylathleen-session-{scope.key}.service'


def command(scope, argv):
    missing = ' '.join(key for key in SESSION_ENV if key not in os.environ)
    return [
        RUN, '--user', '--quiet', '--collect', '--service-type=exec', '--unit=' + unit(scope),
        '--property=Restart=on-failure', f'--property=RestartSec={DELAY}s',
        f'--property=StartLimitIntervalSec={WINDOW}s', f'--property=StartLimitBurst={BURST}',
        '--property=UnsetEnvironment=' + missing,
        *(f'--setenv={key}={os.environ[key]}' for key in SESSION_ENV if key in os.environ),
        '--', *argv,
    ]


def forward(scope, args):
    """Join a simultaneous login, activation or pending automatic restart."""
    request = b'status' if args.attach else b'icons' if args.icons or args.offline else b'reload'
    deadline = time.monotonic() + DELAY + 2
    while time.monotonic() < deadline:
        try:
            with scope.connect(request) as client:
                client.settimeout(1)
                if client.recv(65536):
                    return True
        except OSError:
            pass
        time.sleep(0.05)
    return False


def start(scope, args):
    executable = [str(Path(sys.argv[0]).absolute())]
    if getattr(sys.modules['__main__'].__spec__, 'name', None) == 'dylathleen.session.service':
        executable = [sys.executable, '-m', 'dylathleen.session.service']
    token = uuid4().hex
    argv = [*executable, '--owner', scope.key, '--activation', token, *sys.argv[1:]]
    if (scope.runtime / 'systemd/private').is_socket() and os.access(RUN, os.X_OK):
        # The manager serializes this name, including during RestartSec. Never
        # bypass a failed start or a pending restart with an unmanaged owner.
        result = subprocess.run(command(scope, [*argv, '--managed']), stderr=subprocess.PIPE, timeout=10)
        if result.returncode and not forward(scope, args):
            LOG.error('Cannot activate %s: %s', unit(scope), result.stderr.decode(errors='replace').strip())
            raise SystemExit(1)
    else:
        # Minimal desktops and test containers without a user manager. Only
        # the original launcher waits, blocking in waitpid while work exists.
        guard = scope.lock('launcher')
        if guard is None:
            forward(scope, args)
            return
        with guard:
            supervise(argv)


def supervise(argv):
    started = []
    while True:
        now = time.monotonic()
        started = [stamp for stamp in started if now - stamp < WINDOW]
        if len(started) >= BURST:
            LOG.error('Session restart limit reached')
            raise SystemExit(1)
        started.append(now)
        status = subprocess.run(argv).returncode
        if status in (0, -signal.SIGTERM, -signal.SIGINT, -signal.SIGHUP, -signal.SIGPIPE):
            return
        time.sleep(DELAY)


class Intent:
    """Remember mode changes across crashes of this activation, never across new logins."""
    def __init__(self, scope, token):
        self.path = scope.directory / (scope.key + '.intent')
        self.token = token
        self.saved = None
        self.published = False
        try:
            data = json.loads(self.path.read_bytes())
            if (data['activation'] == token and
                    all(type(data[k]) is bool for k in ('background', 'offline', 'auto', 'tray'))):
                self.saved = data
        except FileNotFoundError:
            pass
        except (OSError, KeyError, TypeError, ValueError, RecursionError):
            LOG.warning('Ignoring invalid session intent')

    def save(self, background, offline, auto, tray):
        state = dict(activation=self.token, background=background, offline=offline, auto=auto, tray=tray)
        # Publish once even when the restarted owner has identical state.
        # This is also the tray's event-driven reconnect signal.
        if not self.published or state != self.saved:
            with NamedTemporaryFile(dir=self.path.parent, delete=False) as stream:
                tmp = Path(stream.name)
                try:
                    stream.write(json.dumps(state).encode())
                    stream.flush()
                    os.replace(tmp, self.path)
                finally:
                    tmp.unlink(missing_ok=True)
            self.saved = state
            self.published = True
