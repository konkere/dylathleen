"""One event loop per local graphical session. No QtWidgets or package managers at login."""
import argparse
import configparser
import json
import logging
import os
import socket
import sys
import time
from pathlib import Path

import yaml
from PyQt5.QtCore import QCoreApplication, QLockFile, QSocketNotifier, Qt, QTimer

from dylathleen.commons.icon_choices import IconChoices
from dylathleen.commons.update_schedule import DROP_IN, TIMER
from dylathleen.session.display import Display
from dylathleen.session.ipc import Scope, launch
from dylathleen.session.watch import Watch
from dylathleen.view.core.config import CoreConfigManager
from dylathleen.view.core.profile import _xdg_dir
from dylathleen.view.core.tray_client import TRAY_CHECK_FILE

LOG = logging.getLogger(__name__)


def override():
    return _xdg_dir('XDG_CONFIG_HOME', '.config') / 'autostart/dylathleen-session.desktop'


def hidden():
    entry = configparser.ConfigParser(interpolation=None)
    try:
        with override().open() as stream:
            entry.read_file(stream)
        return (entry.getboolean('Desktop Entry', 'Hidden', fallback=False)
                or not entry.getboolean('Desktop Entry', 'X-GNOME-Autostart-enabled', fallback=True))
    except FileNotFoundError:
        return False
    except (OSError, configparser.Error, ValueError):
        return True


def legacy_running(scope):
    path = scope.runtime / 'dylathleen-tray.lock'
    if not path.exists():
        return False
    lock = QLockFile(str(path))
    lock.setStaleLockTime(0)
    if not lock.tryLock():
        return True
    lock.unlock()
    return False


def timer(callback):
    result = QTimer()
    result.setSingleShot(True)
    result.setTimerType(Qt.PreciseTimer)
    result.timeout.connect(callback)
    return result


class Session:
    def __init__(self, scope, args):
        self.scope = scope
        self.manager = CoreConfigManager()
        self.store = IconChoices()
        self.peers = {}
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.server.bind(scope.address)
        self.server.listen(16)
        self.server.setblocking(False)
        self.listener = QSocketNotifier(self.server.fileno(), QSocketNotifier.Read)
        self.listener.activated.connect(self.accept)
        self.display = Display(self.stop)
        self.watch = Watch(self.changed)
        self.reload = timer(self.reconcile)
        self.deadline = timer(self.start_check)
        self.grace = timer(self.idle)
        self.dirty = {'all'}
        self.checks = self.icons = self.stopping = self.auto = False
        self.busy_retries = 0
        self.worker = self.requested = None
        self.reschedule = False
        self.report = {}
        self.offline = args.offline
        self.background = not (args.attach or args.icons)
        if args.attach:
            self.grace.start(5000)

    def start(self):
        self.reconcile()

    def changed(self, groups):
        self.dirty.update(groups)
        if not self.reload.isActive():
            self.reload.start(75)

    def accept(self):
        try:
            peer, _ = self.server.accept()
        except BlockingIOError:
            return
        if not self.scope.matches(peer) or len(self.peers) >= 32:
            peer.close()
            return
        peer.setblocking(False)
        reader = QSocketNotifier(peer.fileno(), QSocketNotifier.Read)
        self.peers[peer] = (reader, None)
        reader.activated.connect(lambda: self.receive(peer))
        QTimer.singleShot(2000, lambda: self.expire(peer))

    def expire(self, peer):
        if peer in self.peers and self.peers[peer][1] is None:
            self.drop(peer)

    def drop(self, peer):
        reader, role = self.peers.pop(peer)
        reader.setEnabled(False)
        reader.deleteLater()
        peer.close()
        if role:
            self.changed({'clients'})
        else:
            self.idle()

    def receive(self, peer):
        try:
            command = peer.recv(32)
        except OSError:
            command = b''
        reader, role = self.peers[peer]
        if command in (b'tray', b'auto', b'offline') and not role:
            self.peers[peer] = (reader, command)
            self.grace.stop()
            if command != b'offline':
                self.background = True
                self.offline = False
            self.changed({'clients'})
        elif command in (b'reload', b'icons'):
            if command != b'icons':
                self.background = True
                self.offline = False
            self.changed({'icons' if command == b'icons' else 'all'})
        elif command == b'check' and role in (b'tray', b'auto') and self.checks:
            self.requested = self.report.get('generation', 0)
            self.changed({'manual'})
        elif command == b'status':
            self.send(peer)
        else:
            self.drop(peer)

    def send(self, peer):
        state = self.report
        data = dict(icons=self.icons, checks=self.checks, available=bool(state.get('keys')),
                    **{k: state[k] for k in ('generation', 'failed', 'counts', 'incomplete', 'review') if k in state})
        try:
            peer.send(json.dumps(data).encode())
        except OSError:
            self.drop(peer)

    def preferences(self):
        try:
            self.config = self.manager.get_config()
            prefs = self.config['background']
            if not isinstance(prefs, dict):
                raise ValueError()
        except (OSError, ValueError, TypeError, KeyError, AttributeError, yaml.YAMLError):
            LOG.warning('Invalid session configuration')
            self.config = self.manager.get_default_config()
            prefs = dict(icons=False)
        self.prefs = prefs
        self.allowed = not hidden()

    def configure(self):
        roles = {role for _, role in self.peers.values()}
        auto = self.allowed and self.background and self.prefs.get('tray') is True
        if auto and not self.auto and not roles.intersection({b'tray', b'auto', b'offline'}):
            if not legacy_running(self.scope):
                self.grace.start(5000)
                launch('dylathleen-tray', '--session-tray', *(['--offline'] if self.offline else []))
        self.auto = auto
        policy = self.prefs.get('updates')
        enabled = ((policy == 'legacy' and b'tray' in roles)
                   or (policy is True and self.allowed and self.background))
        self.checks = enabled and not self.offline and b'offline' not in roles
        if self.checks and legacy_running(self.scope):
            self.checks = False

    def watch_files(self):
        paths = {Path(self.manager.file_path): 'config', override(): 'config'}
        if self.allowed and self.prefs.get('icons') is True:
            paths[self.store.directory / 'choices-v1.json'] = 'icons'
        if self.checks:
            paths.update({Path(TRAY_CHECK_FILE): 'marker', self.scope.directory / 'report.json': 'result',
                          DROP_IN: 'config', Path('/etc/systemd/system/timers.target.wants') / TIMER: 'config'})
        self.watch.set(paths)

    def read_icons(self):
        try:
            self.icons = self.allowed and self.prefs.get('icons') is True and self.store.needs_session()
            self.busy_retries = 0
        except BlockingIOError:
            if self.busy_retries < 7:
                self.dirty.add('icons')
                self.reload.start(50 << self.busy_retries)
                self.busy_retries += 1
        except (OSError, ValueError):
            LOG.warning('Unreadable icon store')

    def reconcile(self):
        if self.stopping:
            return
        dirty, self.dirty = self.dirty, set()
        config_changed = bool(dirty & {'all', 'config', 'clients'})
        was_enabled = self.checks
        if config_changed:
            self.preferences()
            self.configure()
        self.watch_files()
        if config_changed or 'icons' in dirty:
            self.read_icons()
        if self.checks:
            other_report = False
            if 'result' in dirty or not was_enabled:
                from dylathleen.session.updates import read_state
                state = read_state(self.scope.directory / 'report.json')
                other_report = state.get('generation') != self.report.get('generation')
                self.report = state
            if config_changed or other_report or dirty & {'marker', 'manual'}:
                self.start_check()
        else:
            self.deadline.stop()
            if self.worker:
                self.worker.cancel()
            self.requested = None
        for peer in list(self.peers):
            self.send(peer)
        self.idle()

    def start_check(self):
        if not self.checks or self.stopping:
            return
        if self.worker:
            self.reschedule = True
            return
        self.reschedule = False
        from dylathleen.session.updates import Check
        self.deadline.stop()
        self.worker = Check(self.scope.directory, self.requested)
        self.worker.finished.connect(self.finished)
        self.worker.start()

    def finished(self):
        worker, self.worker = self.worker, None
        if self.stopping or not self.checks:
            self.idle()
            return
        if worker.isInterruptionRequested():
            self.changed({'config'})
            return
        if not worker.busy:
            if self.requested == worker.requested:
                self.requested = None
            self.report = worker.state
            if worker.alert and isinstance(self.config['system'], dict) and self.config['system'].get('notifications'):
                from dylathleen.session.updates import notify
                notify(self.report, self.config['locale'])
            for peer in list(self.peers):
                self.send(peer)
        if worker.delay is not None:
            self.deadline.start(max(1, int(worker.delay * 1000)))
        if self.reschedule or (not worker.busy and (self.requested is not None or worker.retry_marker)):
            self.changed({'marker'})
        self.idle()

    def idle(self):
        if self.worker:
            return
        if self.stopping or not (self.peers or self.icons or self.grace.isActive() or self.reload.isActive()
                                 or self.deadline.isActive()):
            QCoreApplication.quit()

    def stop(self):
        self.stopping = True
        if self.worker:
            self.worker.cancel()
        self.listener.setEnabled(False)
        self.idle()

    def close(self):
        self.watch.close()
        self.display.close()
        self.server.close()
        for peer in self.peers:
            peer.close()


def main():
    parser = argparse.ArgumentParser()
    for flag in ('attach', 'icons', 'offline', 'reload'):
        parser.add_argument('--' + flag, action='store_true')
    args = parser.parse_args()
    if os.geteuid() == 0 or os.getenv('XDG_SESSION_TYPE', 'x11') != 'x11':
        return
    if not args.attach and hidden():
        return
    try:
        scope = Scope()
        for _ in range(10):
            lock = scope.lock('core')
            if lock:
                break
            if args.attach:
                return
            try:
                with scope.connect(b'icons' if args.icons or args.offline else b'reload') as client:
                    client.settimeout(1)
                    client.recv(65536)
                    return
            except OSError:
                time.sleep(0.05)
        if not lock:
            return
        with lock:
            app = QCoreApplication(sys.argv)
            owner = Session(scope, args)
            QTimer.singleShot(0, owner.start)
            try:
                app.exec_()
            finally:
                owner.close()
    except (OSError, ValueError, KeyError) as error:
        LOG.warning('Cannot start the session service: %s', error)


if __name__ == '__main__':
    main()
