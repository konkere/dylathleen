import os
import socket
import time
from collections import OrderedDict
from functools import wraps
from threading import Thread

import dbus
import dbus.service
from dbus.mainloop.glib import DBusGMainLoop
from dbus.types import UnixFd
from gi.repository import GLib

from dylathleen.daemon import inventory, operations, checks, timer
from dylathleen.daemon.protocol import ACTION, NAME, PATH, UPGRADE_TIMEOUT
from dylathleen.commons.command_launcher import LauncherError, LauncherStore, TOKEN, command_name
from dylathleen.gems.appimage.launchers import AppImageTarget
from dylathleen.gems.debget.privileged import LIMIT, package
from dylathleen.gems.flatpak.launchers import FlatpakTarget
from dylathleen.commons.update_schedule import valid_minutes

def method(interface, *, in_signature, out_signature, **options):
    def decorate(function):
        @wraps(function)
        def checked(self, *args, message, **kwargs):
            # dbus-python advertises the input signature, but dispatches messages
            # with other signatures too. Reject them before validation or Polkit.
            if message.get_signature() != in_signature:
                raise dbus.DBusException('Unexpected argument signature',
                                         name='org.freedesktop.DBus.Error.InvalidArgs')
            return function(self, *args, **kwargs)

        return dbus.service.method(interface, in_signature=in_signature, out_signature=out_signature,
                                   message_keyword='message', **options)(checked)
    return decorate


mutation = dict(sender_keyword='sender', async_callbacks=('success', 'failure'))


class Backend(dbus.service.Object):
    def __init__(self, bus, loop):
        self.name = dbus.service.BusName(NAME, bus, do_not_queue=True)
        super().__init__(self.name, PATH)
        self.bus = bus
        self.loop = loop
        self.last = time.monotonic()
        self.pending = set()
        self.upgrades = {}
        self.active = None
        self.jobs = OrderedDict()
        self.sequence = 0
        self.want_online = False
        self.queued_refresh = None
        bus.add_signal_receiver(self.connection_changed, signal_name='NameOwnerChanged',
                                dbus_interface='org.freedesktop.DBus', bus_name='org.freedesktop.DBus')
        GLib.timeout_add_seconds(10, self.idle)

    def idle(self):
        now = time.monotonic()
        self.upgrades = {sender: upgrade for sender, upgrade in self.upgrades.items() if upgrade[0] > now}
        if not self.active and not self.pending and not self.upgrades and now - self.last > 60:
            self.loop.quit()
        return True

    def connection_changed(self, name, old, new):
        if old and not new:
            self.upgrades.pop(name, None)

    @method(NAME, in_signature='asas', out_signature='', **mutation)
    def BeginUpgrade(self, debget, binaries, sender, success, failure, message=None):
        if (not debget and not binaries or len(debget) + len(binaries) > 1024
                or any(not key or len(key) > 4096 for key in binaries)):
            raise ValueError('Invalid system upgrade selection')
        targets = {'deb-get': {package(name) for name in debget}, 'bin': set(binaries)}

        def begin():
            expiry, _ = self.upgrades.get(sender, (0, {}))
            if expiry <= time.monotonic():
                self.upgrades.pop(sender, None)
            if sender in self.upgrades or len(self.upgrades) >= 8 or not self.bus.name_has_owner(sender):
                raise ValueError('System upgrade authorization unavailable')
            self.upgrades[sender] = (time.monotonic() + UPGRADE_TIMEOUT, targets)
            return ()

        self.authorize(sender, success, failure, begin)

    def use_upgrade(self, sender, backend, key, start):
        expiry, targets = self.upgrades.get(sender, (0, {}))
        if expiry <= time.monotonic() or key not in targets.get(backend, ()):
            raise dbus.DBusException('System upgrade authorization is no longer available',
                                     name=NAME + '.UpgradeUnavailable')
        if self.active:
            raise dbus.DBusException('Another system operation is running', name=NAME + '.Busy')
        result = start()
        targets[backend].remove(key)
        if not any(targets.values()):
            del self.upgrades[sender]
        return result

    def reserve_job(self, label, status):
        self.sequence += 1
        self.jobs[self.sequence] = (label, status, '')
        if len(self.jobs) > 32:
            self.jobs.popitem(last=False)
        return self.sequence

    def start(self, label, function):
        if self.active:
            raise ValueError('Another system operation is running')
        job = self.reserve_job(label, 'running')
        self.active = job
        self.run_job(job, label, function)
        return job

    def run_job(self, job, label, function):
        def work():
            try:
                function()
                status, error = 'done', ''
            except LauncherError as exc:
                status, error = 'failed', exc.code
            except Exception as exc:
                # Privileged subprocess output and paths must not reach the public bus.
                status, error = 'failed', f'{label} failed ({type(exc).__name__})'
            GLib.idle_add(self.finish, job, label, status, error)

        Thread(target=work, daemon=False).start()

    def finish(self, job, label, status, error):
        if label == 'refresh' and status == 'done' and self.want_online and not self.did_online:
            self.run_job(job, label, self.refresh_inventory)
            return False
        self.jobs[job] = label, status, error
        self.active = None
        self.want_online = False
        self.last = time.monotonic()
        if self.queued_refresh is not None:
            refresh, self.want_online = self.queued_refresh
            self.queued_refresh = None
            self.did_online = False
            self.active = refresh
            self.jobs[refresh] = ('refresh', 'running', '')
            self.run_job(refresh, 'refresh', self.refresh_inventory)
        return False

    def authorize(self, sender, success, failure, begin):
        if sender in self.pending or len(self.pending) >= 8:
            raise ValueError('Authorization busy')
        self.pending.add(sender)

        def denied(error):
            self.pending.discard(sender)
            failure(dbus.DBusException('Authorization unavailable or denied', name=NAME + '.Denied'))

        def decision(answer):
            self.pending.discard(sender)
            if not answer[0]:
                denied(None)
                return
            try:
                success(*begin())
            except Exception as error:
                failure(error)
        try:
            policy = self.bus.get_object('org.freedesktop.PolicyKit1', '/org/freedesktop/PolicyKit1/Authority',
                                         introspect=False)
            policy.CheckAuthorization(('system-bus-name', {'name': sender}), ACTION, {}, 1, '',
                                      dbus_interface='org.freedesktop.PolicyKit1.Authority',
                                      signature='(sa{sv})sa{ss}us', reply_handler=decision, error_handler=denied,
                                      timeout=120)
        except Exception as error:
            denied(error)

    @method(NAME, in_signature='', out_signature='a{sa{ss}}a{s(sss)}a{ss}as')
    def GetInventory(self, message=None):
        data = inventory.load()
        bins = {k: {f: str(v).lower() if isinstance(v, bool) else str(v) for f, v in row.items()}
                for k, row in data.get('bins', {}).items()}
        return bins, data.get('debget', {}), data.get('updates', {}), data.get('stale', [])

    @method(NAME, in_signature='u', out_signature='u', **mutation)
    def ConfigureTimer(self, minutes, sender, success, failure, message=None):
        minutes = int(minutes)
        if not valid_minutes(minutes):
            raise ValueError('Check interval must be zero or 5 to 10080 minutes')
        self.authorize(sender, success, failure, lambda: (self.start('timer', lambda: timer.configure(minutes)),))

    @method(NAME, in_signature='sssssb', out_signature='u', **mutation)
    def FlatpakLauncher(self, action, key, name, previous, revision, ssh, sender, success, failure, message=None):
        if len(key) > 550:
            raise ValueError('Invalid Flatpak launcher target')
        self.change_launcher(FlatpakTarget.from_key(key), action, name, previous, revision, ssh, sender, success, failure)

    @method(NAME, in_signature='sssssb', out_signature='u', **mutation)
    def AppImageLauncher(self, action, key, name, previous, revision, ssh, sender, success, failure, message=None):
        if len(key) != 41:
            raise ValueError('Invalid AppImage launcher target')
        self.change_launcher(AppImageTarget.from_key(key), action, name, previous, revision, ssh, sender, success, failure)

    def change_launcher(self, target, action, name, previous, revision, ssh, sender, success, failure):
        if action not in ('save', 'remove', 'prune'):
            raise ValueError('Invalid launcher request')
        if action == 'prune':
            if name or previous or revision or ssh:
                raise ValueError('Unexpected launcher fields')
        else:
            command_name(name)
            if action == 'remove' and (previous or ssh or not TOKEN.fullmatch(revision)):
                raise ValueError('Invalid launcher removal')
            if action == 'save' and (bool(previous) != bool(revision) or revision and not TOKEN.fullmatch(revision)):
                raise ValueError('Invalid launcher revision')
            if previous:
                command_name(previous)

        def begin():
            creator = int(self.bus.get_unix_user(sender))
            if target.backend == 'appimage' and creator <= 0:
                raise LauncherError('appimage_foreign_user')
            store = LauncherStore.system()

            def run():
                if action == 'save':
                    if target.shared and not target.system_installed():
                        raise LauncherError('invalid_target')
                    store.save(name, target.key, creator, bool(ssh), target.script(bool(ssh), creator), previous, revision)
                elif action == 'remove':
                    store.remove(name, revision, target.key, creator)
                elif not target.shared:
                    store.prune(target.key, creator)
                elif not target.system_installed():
                    store.prune(target.key, None)

            return (self.start('launcher', run),)

        self.authorize(sender, success, failure, begin)

    @method(NAME, in_signature='u', out_signature='sss')
    def GetOperation(self, job, message=None):
        return self.jobs[int(job)]

    @method(NAME, in_signature='b', out_signature='u')
    def Refresh(self, online, message=None):
        online = bool(online)
        if self.active:
            if self.jobs[self.active][0] == 'refresh':
                self.want_online |= online
                return self.active
            if self.queued_refresh is None:
                job = self.reserve_job('refresh', 'queued')
                self.queued_refresh = (job, online)
            else:
                job, requested_online = self.queued_refresh
                self.queued_refresh = (job, requested_online or online)
            return job
        self.want_online = online
        self.did_online = False
        return self.start('refresh', self.refresh_inventory)

    def refresh_inventory(self):
        data = inventory.inventory(inventory.load())
        inventory.persist(data)
        if self.want_online:
            self.did_online = True
            checks.refresh(data)

    def stream(self, request):
        client, server = socket.socketpair()
        try:
            def run():
                try:
                    operations.debget(request, server)
                finally:
                    inventory.persist(inventory.inventory(inventory.load()))
            job = self.start('deb-get', run)
            return job, UnixFd(client)
        except Exception:
            server.close()
            raise
        finally:
            client.close()

    @method(NAME, in_signature='sas', out_signature='uh', **mutation)
    def DebGet(self, action, packages, sender, success, failure, message=None):
        if action not in operations.ACTIONS or len(packages) != (0 if action in ('update', 'catalogue', 'upgrade') else 1):
            raise ValueError('Invalid deb-get operation')
        request = {'operation': 'native', 'action': action, 'packages': [package(p) for p in packages]}
        if action == 'upgrade-selected':
            success(*self.use_upgrade(sender, 'deb-get', request['packages'][0], lambda: self.stream(request)))
            return
        self.authorize(sender, success, failure, lambda: self.stream(request))

    @method(NAME, in_signature='sssss', out_signature='uh', **mutation)
    def Recipe(self, action, name, expected, revision, source, sender, success, failure, message=None):
        if action not in operations.RECIPES or len(source.encode()) > LIMIT or len(expected) > 64 or len(revision) > 64:
            raise ValueError('Invalid recipe operation')
        request = dict(operation=action, name=package(name), expected=expected or None, revision=revision, source=source)
        self.authorize(sender, success, failure, lambda: self.stream(request))

    @method(NAME, in_signature='ssa{ss}a{ss}sah', out_signature='u', **mutation)
    def Bin(self, action, key, expected, entry, directory, files, sender, success, failure, message=None):
        scoped_update = action == 'upgrade-selected'
        if scoped_update:
            action = 'update'
        if (action not in ('install', 'replace', 'update', 'pin', 'unpin', 'remove', 'migrate')
                or len(files) != int(action in ('install', 'replace', 'update')) or max(len(key), len(directory)) > 4096
                or any(k not in inventory.FIELDS or len(v) > 4096 for d in (entry, expected) for k, v in d.items())):
            raise ValueError('Invalid bin arguments')
        def unpack(fields):
            data = dict(fields)
            if 'pinned' in data:
                data['pinned'] = data['pinned'] == 'true'
            return data

        def run():
            if files:
                with os.fdopen(files[0].take(), 'rb') as artifact:
                    operations.bin_change(action, key, unpack(expected), unpack(entry), directory, artifact)
            else:
                operations.bin_change(action, key, unpack(expected), unpack(entry), directory)
            inventory.persist(inventory.inventory(inventory.load()))
        if scoped_update:
            success(self.use_upgrade(sender, 'bin', key, lambda: self.start('bin', run)))
        else:
            self.authorize(sender, success, failure, lambda: (self.start('bin', run),))


def main():
    os.environ.clear()
    os.environ.update(HOME='/root', PATH='/usr/sbin:/usr/bin:/sbin:/bin', LC_ALL='C.UTF-8')
    DBusGMainLoop(set_as_default=True)
    loop = GLib.MainLoop()
    Backend(dbus.SystemBus(), loop)
    loop.run()
