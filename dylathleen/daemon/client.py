"""Synchronous system-bus client for the managers' existing worker threads."""
import fcntl
import json
import os
import shutil
import socket
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import replace

from dylathleen.api.progress import Phase, Progress, StopMode
from dylathleen.commons.polkit import tty_agent
from dylathleen.daemon.inventory import load
from dylathleen.daemon.protocol import NAME, PATH, UPGRADE_TIMEOUT


class AuthorizationDenied(OSError):
    pass


class UpgradeCancelled(Exception):
    pass


_upgrade_session = ContextVar('system_upgrade_session', default=None)


class UpgradeSession:
    def __init__(self, bus, targets):
        self.bus = bus
        self.remaining = {kind: list(dict.fromkeys(names)) for kind, names in targets.items()}
        self.authorize()

    def authorize(self):
        self.api = interface(self.bus)
        _authorized_call(self.api.BeginUpgrade, self.remaining.get('deb-get', ())[:], self.remaining.get('bin', ())[:],
                         signature='asas', timeout=125)
        self.expires_at = time.monotonic() + UPGRADE_TIMEOUT

    def start(self, kind, key, method, *args, **kwargs):
        if key not in self.remaining.get(kind, ()):
            raise AuthorizationDenied('Package is outside the remaining system upgrade selection')
        # A long download can outlive the authorization without discarding its artifact.
        if time.monotonic() >= self.expires_at:
            self.authorize()
        api = self.api
        try:
            job = _upgrade_call(getattr(api, method), *args, **kwargs)
        except AuthorizationDenied:
            if time.monotonic() < self.expires_at:
                raise
            self.authorize()
            api = self.api
            job = _upgrade_call(getattr(api, method), *args, **kwargs)
        self.remaining[kind].remove(key)
        return api, job


@contextmanager
def upgrade_session(targets):
    if not any(targets.values()):
        yield
        return

    import dbus

    bus = dbus.SystemBus(private=True)
    try:
        token = _upgrade_session.set(UpgradeSession(bus, targets))
        try:
            yield
        finally:
            _upgrade_session.reset(token)
    finally:
        bus.close()


def _authorized_call(method, *args, **kwargs):
    from dbus import DBusException

    try:
        return method(*args, **kwargs)
    except DBusException as error:
        if error.get_dbus_name() == NAME + '.UpgradeUnavailable':
            raise AuthorizationDenied(str(error)) from error
        if error.get_dbus_name() != NAME + '.Denied':
            raise
        hint = tty_agent.failure_hint()
        message = f'{error}\n{hint}' if hint else str(error)
        raise AuthorizationDenied(message) from error


def _upgrade_call(method, *args, **kwargs):
    from dbus import DBusException

    deadline = time.monotonic() + 90
    while True:
        try:
            return _authorized_call(method, *args, **kwargs)
        except DBusException as error:
            # The daemon returns Busy before starting or consuming a target.
            if error.get_dbus_name() != NAME + '.Busy' or time.monotonic() >= deadline:
                raise
            time.sleep(.2)


def interface(bus=None):
    import dbus
    if bus is None:
        bus = dbus.SystemBus(private=True)
    return dbus.Interface(bus.get_object(NAME, PATH, introspect=False), NAME)


def wait(api, job):
    while True:
        _, status, error = api.GetOperation(job, signature='u')
        if status == 'done':
            return
        if status == 'failed':
            raise OSError(str(error))
        time.sleep(.2)


def configure_timer(minutes):
    api = interface()
    wait(api, _authorized_call(api.ConfigureTimer, minutes, signature='u', timeout=125))


def change_launcher(action, target, name='', previous='', revision='', ssh=False):
    api = interface()
    wait(api, _authorized_call(getattr(api, target.bus_method), action, target.key, name, previous, revision, ssh,
                               signature='sssssb', timeout=125))


def refresh(online):
    try:
        api = interface()
        wait(api, api.Refresh(online, signature='b'))
        return load(), ''
    except Exception:
        return load(), 'System service unavailable. Showing last known package data.'


def change_bin(request, artifact):
    from dbus.types import UnixFd

    def fields(data):
        return {k: ('true' if v else 'false') if isinstance(v, bool) else str(v) for k, v in (data or {}).items()}

    is_update = bool(artifact and request.get('expected') and not request.get('replace_hash'))
    session = _upgrade_session.get() if is_update else None
    files = []
    entry = request.get('entry')
    if artifact:
        action = 'update' if is_update else 'install'
        if session is not None:
            action = 'upgrade-selected'
        if request.get('replace_hash'):
            action = 'replace'
        with artifact.open('rb') as source, os.fdopen(os.memfd_create('bin', os.MFD_ALLOW_SEALING), 'w+b') as staged:
            shutil.copyfileobj(source, staged)
            staged.flush()
            fcntl.fcntl(staged, fcntl.F_ADD_SEALS, fcntl.F_SEAL_WRITE | fcntl.F_SEAL_GROW | fcntl.F_SEAL_SHRINK)
            staged.seek(0)
            files.append(UnixFd(staged))
    elif request['operation'] == 'migrate':
        action = 'migrate'
    elif entry is None:
        action = 'remove'
    else:
        action = 'pin' if entry.get('pinned') else 'unpin'
    key = request.get('key', '')
    expected = request.get('expected') or ({'hash': request['replace_hash']} if action == 'replace' else None)
    args = (action, key, fields(expected), fields(entry), request['directory'], files)
    if session is not None:
        api, job = session.start('bin', key, 'Bin', *args, signature='ssa{ss}a{ss}sah', timeout=125)
    else:
        api = interface()
        job = _authorized_call(api.Bin, *args, signature='ssa{ss}a{ss}sah', timeout=125)
    wait(api, job)
    return {'bins': load().get('bins', {})}


def debget(request, token, watcher, confirm):
    from dylathleen.gems.debget import client
    def report_progress(event):
        if request['operation'] == 'native':
            event = replace(event, stop_mode=StopMode.AFTER_CURRENT)
        publish = getattr(watcher, 'report_progress', None)
        if publish is not None:
            publish(event)

    if request['operation'] == 'native':
        report_progress(Progress(Phase.AUTHORIZING))
    if request.get('action') == 'upgrade-selected':
        session = _upgrade_session.get()
        if session is None:
            raise AuthorizationDenied('No system upgrade authorization')
        packages = request['packages']
        api, (job, descriptor) = session.start('deb-get', packages[0], 'DebGet', 'upgrade-selected',
                                               packages, signature='sas', timeout=125)
    elif request['operation'] == 'native':
        api = interface()
        job, descriptor = _authorized_call(api.DebGet, request['action'], request['packages'],
                                           signature='sas', timeout=125)
    else:
        api = interface()
        job, descriptor = _authorized_call(api.Recipe, request['operation'], request['name'], request.get('expected') or '',
                                           request.get('revision', ''), request.get('source', ''),
                                           signature='sssss', timeout=125)
    lines, events = [], []
    cancelled = structured = False
    with socket.socket(fileno=descriptor.take()) as peer, peer.makefile('r', errors='replace') as reader:
        peer.sendall(token.encode() + b'\n')
        report_progress(Progress(Phase.PREPARING))
        for raw in reader:
            line = client.ESCAPES.sub('', raw).strip()
            if line.startswith(client.MARKER):
                try:
                    event = json.loads(line[len(client.MARKER):])
                except ValueError:
                    watcher.print(line)
                    lines.append(line)
                    continue
                if not isinstance(event, dict):
                    continue
                kind = event.get('event')
                if kind == 'progress':
                    progress = client.native_progress(event)
                    if progress is not None:
                        structured = True
                        report_progress(progress)
                    continue
                events.append(event)
                if kind == 'transaction':
                    approved = confirm(event['plan'])
                    peer.sendall(b'yes\n' if approved else b'no\n')
                    cancelled |= not approved
                elif kind == 'apt-running' and not structured:
                    report_progress(Progress(Phase.APPLYING))
                elif kind == 'apt-finished' and not structured:
                    report_progress(Progress(Phase.FINALIZING))
            elif line:
                # A client may briefly run with an older installed service. Its
                # terminal frames carry no versioned measurements.
                if client.wget_measurement(line) is not None or client.curl_measurement(line) is not None:
                    continue
                lines.append(line)
                watcher.print(line)
                if client.EULA.search(line):
                    approved = confirm('\n'.join(lines[-80:]))
                    peer.sendall(b'1\n' if approved else b'2\n')
                    cancelled |= not approved
    errors = [e['message'] for e in events if e.get('event') == 'error']
    try:
        wait(api, job)
    except OSError as error:
        if cancelled:
            failure = client.Cancelled()
        elif errors:
            failure = OSError('\n'.join(errors))
        else:
            failure = error
        failure.operation_log = (*lines[-400:], *errors)
        raise failure
    if cancelled:
        failure = client.Cancelled()
        failure.operation_log = lines[-400:]
        raise failure
    return lines, events
