"""End-to-end checks inside a disposable Jammy guest with native deb-get installed."""
import importlib.util
import json
import os
import socket
import subprocess
import sys
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

from dylathleen.api.progress import Phase
from dylathleen.daemon import client
from dylathleen.gems.bin.client import BinRegistry
from dylathleen.gems.debget.privileged import MARKER


class Watcher:
    def __init__(self):
        self.measurements = []

    def print(self, text):
        print(text, flush=True)

    def report_progress(self, event):
        self.measurements.append(event)


def invoke(action, name=None, approval='yes', user=False, **kwargs):
    cmd = ['runuser', '-u', 'tester', '--', sys.executable, __file__, 'debget', action, name or '', approval]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=240)
    return proc.returncode, proc.stdout


def debget(action, name, approval):
    watcher = Watcher()
    lines, events = client.debget({'operation': 'native', 'action': action, 'packages': [name] if name else []},
                                  '', watcher, lambda plan: approval == 'yes')
    if action in ('install', 'reinstall', 'remove', 'purge'):
        assert any(p.phase is Phase.APPLYING and p.fraction is not None for p in watcher.measurements), watcher.measurements
    if action == 'install' and name == 'dylath-test-direct':
        from dylathleen.gems.debget.privileged import curl_measurement, wget_measurement

        assert any(p.phase is Phase.DOWNLOADING and p.fraction is not None for p in watcher.measurements), watcher.measurements
        assert all(wget_measurement(line) is None and curl_measurement(line) is None for line in lines), lines
    for event in events:
        print(MARKER + json.dumps(event))


def bin_roundtrip():
    import hashlib
    from tests.gems.bin.test_integration import BinIntegrationTest
    from dylathleen.gems.bin.client import BinCommand
    test = BinIntegrationTest()
    test.setUp(live_backend=True)
    try:
        target = '/usr/local/bin/dylath-test-tool'
        registry = BinRegistry(True)
        repo = test.repository('https://github.com/example/tool')
        release = repo.release('v1.0.0')
        with BinCommand('bin') as cmd:
            entry = cmd.install(release.url, 'tool-v1.0.0-linux.tar.gz', 'tool-v1.0.0/tool')
            registry.save(target, None, entry, '/usr/local/bin', cmd.target)
        row = registry.read()['bins'][target]
        assert hashlib.sha256(Path(target).read_bytes()).hexdigest() == row['hash']
        assert subprocess.check_output([target], text=True).strip() == 'tool v1.0.0'
        for pinned in (True, False):
            registry.save(target, row, {**row, 'pinned': pinned}, '/usr/local/bin')
            row = registry.read()['bins'][target]
            assert row['pinned'] == pinned
        with BinCommand('bin', row) as cmd:
            upgraded = cmd.update()
            registry.save(target, row, upgraded, '/usr/local/bin', cmd.target)
        assert subprocess.check_output([target], text=True).strip() == 'tool v2.0.0'
        moved = registry.migrate('/opt/dylath-test/bin')['bins']
        key = '/opt/dylath-test/bin/dylath-test-tool'
        registry.save(key, moved[key], None, '/opt/dylath-test/bin')
        assert not Path(key).exists()
    finally:
        test.doCleanups()


def upgrade_scoped(names):
    from tests.gems.bin.test_integration import BinIntegrationTest
    from dylathleen.gems.bin.client import BinCommand

    def update(name):
        return client.debget({'operation': 'native', 'action': 'upgrade-selected', 'packages': [name]},
                             '', Watcher(), lambda plan: False)

    def denied(name):
        try:
            update(name)
        except client.AuthorizationDenied:
            return
        raise AssertionError(f'Unexpected authorization to upgrade {name}')

    test = BinIntegrationTest()
    test.setUp(live_backend=True)
    try:
        registry = BinRegistry(True)
        targets = ['/usr/local/bin/dylath-test-one', '/usr/local/bin/dylath-test-two']
        repo = test.repository('https://github.com/example/tool')
        release = repo.release('v1.0.0')
        for target in targets:
            with BinCommand('bin') as command:
                entry = command.install(release.url, 'tool-v1.0.0-linux.tar.gz', 'tool-v1.0.0/tool')
                registry.save(target, None, entry, '/usr/local/bin', command.target)
        rows = registry.read()['bins']
        first, failed, second, excluded = names
        denied(first)
        with client.upgrade_session({'deb-get': names[:3], 'bin': targets}):
            denied(excluded)
            for name in (first, failed, second):
                try:
                    _, events = update(name)
                except OSError:
                    assert name == failed
                else:
                    assert name != failed and not any(event['event'] == 'transaction' for event in events), events
            denied(first)
            for target in targets:
                with BinCommand('bin', rows[target]) as command:
                    upgraded = command.update()
                    registry.save(target, rows[target], upgraded, '/usr/local/bin', command.target)
                assert subprocess.check_output([target], text=True).strip() == 'tool v2.0.0'
        denied(second)
    finally:
        test.doCleanups()


def test_scoped_upgrade(fixtures, directory):
    names = ['dylath-test-selected-one', 'dylath-test-selected-failed',
             'dylath-test-selected-two', 'dylath-test-selected-excluded']
    first, failed, second, excluded = names
    old = [fixtures.build(directory, name) for name in names]
    for name in (first, second, excluded):
        fixtures.build(directory, name, '2.0')
    fixtures.command('dpkg', '-i', *map(str, old), stdout=subprocess.DEVNULL)
    server = ThreadingHTTPServer(('127.0.0.1', 0), partial(SimpleHTTPRequestHandler, directory=str(directory)))
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with fixtures.STATE.open('a') as state:
            for name in names:
                state.write(f'{name} 1 direct\n')
                recipe = fixtures.FIXTURE.replace('VERSION_PUBLISHED=1.0', 'VERSION_PUBLISHED=2.0').replace(
                    'https://example.invalid/fixture.deb', f'http://127.0.0.1:{server.server_port}/{name}-2.0.deb')
                (fixtures.RECIPES / name).write_text(recipe)
        subprocess.run(['runuser', '-u', 'tester', '--', sys.executable, __file__, 'upgrade-scoped', *names], check=True)
        assert [fixtures.version(name) for name in names] == ['2.0', '1.0', '2.0', '1.0']
        print('Scoped deb-get and system bin upgrades, denial, partial failure and exclusions verified.')
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def concurrent_operations():
    import dbus
    api = client.interface()
    try:
        api.Refresh('yes', signature='s')
    except dbus.DBusException as error:
        assert error.get_dbus_name() == 'org.freedesktop.DBus.Error.InvalidArgs', error
    else:
        raise AssertionError('Refresh accepted an invalid wire signature')
    job, descriptor = api.Recipe('backups', 'fixture', '', '', '', signature='sssss')
    with socket.socket(fileno=descriptor.take()) as peer:
        assert api.GetOperation(job, signature='u')[1] == 'running'
        queued = api.Refresh(False, signature='b')
        assert queued != job and api.GetOperation(queued, signature='u')[1] == 'queued'
        assert api.Refresh(True, signature='b') == queued
        assert api.GetOperation(job, signature='u')[1] == 'running'
        peer.sendall(b'\n')
        with peer.makefile('r') as result:
            assert any('backups' in line for line in result)
    client.wait(api, job)
    client.wait(api, queued)


def launcher_roundtrip(expect_denied):
    from dylathleen.commons.command_launcher import LauncherStore
    from dylathleen.gems.appimage.launchers import AppImageTarget
    from dylathleen.gems.flatpak.launchers import FlatpakTarget

    store = LauncherStore.system()
    targets = (FlatpakTarget('user', 'org.example.DylathLeenFixture', 'x86_64', 'stable'), AppImageTarget('b' * 32))
    for target in targets:
        name = f'dylath-test-{target.backend}-command'
        try:
            client.change_launcher('save', target, name, ssh=True)
        except client.AuthorizationDenied:
            assert expect_denied and not (store.path / name).exists()
            continue
        assert not expect_denied
        launcher, = store.list(target.key, os.geteuid())
        assert launcher.intact and launcher.ssh and launcher.contents == target.script(True, os.geteuid())
        assert (store.path / name).stat().st_uid == 0
        renamed = name + '-renamed'
        client.change_launcher('save', target, renamed, name, launcher.revision)
        assert not (store.path / name).exists()
        launcher, = store.list(target.key, os.geteuid())
        client.change_launcher('remove', target, renamed, revision=launcher.revision)
        assert not (store.path / renamed).exists()
        client.change_launcher('save', target, name)
        client.change_launcher('prune', target)
        assert not store.list(target.key, os.geteuid())
        print(f'{target.backend} launcher D-Bus ownership, rename, delete and scoped cleanup verified.')


def main():
    assert os.geteuid() == 0 and os.environ['DYLATHLEEN_TEST_CONTAINER'] == '1'
    base = Path(__file__).with_name('check-debget.py')
    spec = importlib.util.spec_from_file_location('fixtures', base)
    fixtures = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fixtures)
    result = subprocess.run(['runuser', '-u', 'tester', '--', sys.executable, __file__, 'debget', 'install',
                             'fixture', 'yes'], capture_output=True, text=True)
    assert result.returncode and 'Denied' in result.stderr, result.stderr
    subprocess.run(['runuser', '-u', 'tester', '--', sys.executable, __file__, 'launcher-denied'], check=True)
    policy = Path('/etc/polkit-1/localauthority/50-local.d/dylath-test.pkla')
    policy.parent.mkdir(parents=True, exist_ok=True)
    policy.write_text('[fixture]\nIdentity=unix-user:tester\nAction=ru.konkere.dylathleen.manage\n'
                      'ResultAny=yes\nResultInactive=yes\nResultActive=yes\n')
    try:
        concurrent_operations()
        subprocess.run(['runuser', '-u', 'tester', '--', sys.executable, __file__, 'launcher'], check=True)
        fixtures.invoke = invoke
        with TemporaryDirectory() as folder:
            fixtures.test_removal(Path(folder))
            fixtures.test_direct_package(Path(folder))
            fixtures.test_supported_cache(user=True)
            test_scoped_upgrade(fixtures, Path(folder))
        subprocess.run(['runuser', '-u', 'tester', '--', sys.executable, __file__, 'bin'], check=True)
    finally:
        policy.unlink()


if __name__ == '__main__':
    if sys.argv[1:2] == ['debget']:
        debget(*sys.argv[2:])
    elif sys.argv[1:2] == ['bin']:
        bin_roundtrip()
    elif sys.argv[1:2] == ['upgrade-scoped']:
        upgrade_scoped(sys.argv[2:])
    elif sys.argv[1:2] in (['launcher'], ['launcher-denied']):
        launcher_roundtrip(sys.argv[1] == 'launcher-denied')
    else:
        main()
