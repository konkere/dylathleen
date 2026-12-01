"""Run in a booted test VM with the previous and candidate Dylath-Leen and deb-get DEBs."""
import hashlib
import importlib.util
import json
import os
import socket
import shutil
import subprocess
import sys
import time
from contextlib import contextmanager
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch, MagicMock

from dylathleen.daemon import client as backend
from dylathleen.gems.debget.client import Cancelled
from dylathleen.daemon.client import interface, refresh, wait
from dylathleen.gems.debget.privileged import MARKER


class Watcher:
    def print(self, line):
        pass

    def change_progress(self, value):
        pass


def version():
    return subprocess.check_output(['dpkg-query', '-Wf', '${Version}', 'dylathleen'], text=True)


def detached_upgrade():
    api = interface()
    job, descriptor = api.DebGet('upgrade-one', ['dylathleen'], signature='sas')
    with socket.socket(fileno=descriptor.take()) as peer, peer.makefile('r') as lines:
        peer.sendall(b'\n')
        for line in lines:
            if line.startswith(MARKER) and json.loads(line[len(MARKER):])['event'] == 'transaction':
                peer.sendall(b'yes\n')
                break
        else:
            raise AssertionError('Missing APT plan')
    # Drop the initiating connection while dpkg is running.
    del api
    wait(interface(), job)


@contextmanager
def noexec_directory():
    with TemporaryDirectory() as root:
        mount = Path(root)
        subprocess.run(['mount', '-t', 'tmpfs', '-o', 'noexec', 'none', mount], check=True)
        try:
            with TemporaryDirectory(dir=mount) as folder:
                yield Path(folder)
        finally:
            subprocess.run(['umount', mount], check=True)


def guard_failures():
    from dylathleen.gems.debget import privileged as helper
    with noexec_directory() as folder:
        try:
            helper.install_guards(folder)
        except PermissionError:
            pass
        else:
            raise AssertionError('Guards on noexec were accepted')
    # A missing installed guard must also fail through the public transaction endpoint.
    held = helper.GUARD.with_name('guard-test-backup')
    helper.GUARD.rename(held)
    try:
        try:
            backend.debget({'operation': 'native', 'action': 'reinstall', 'packages': ['dylathleen']},
                           '', Watcher(), lambda _: True)
        except OSError as error:
            assert 'debget-guard' in str(error), error
        else:
            raise AssertionError('Missing guard was accepted')
    finally:
        held.rename(helper.GUARD)
    with TemporaryDirectory(dir='/usr/lib/dylathleen') as root:
        folder = Path(root)
        helper.install_guards(folder)
        for name in ('apt', 'apt-get', 'aptitude'):
            (folder / name).unlink()
            assert shutil.which(name, path=root) is None


def authenticated_check(recipe, source):
    from dylathleen.daemon import checks, inventory
    recipe.write_text(source + '''
get_github_releases "example/test" "latest"
if [ ! -r /etc/dylathleen/github-token ] && [ ! -x /usr/bin/apt-get ]; then
    URL=$(grep -m1 browser_download_url "${CACHE_FILE}" | cut -d '"' -f4)
    VERSION_PUBLISHED=${URL##*/tool_}
    VERSION_PUBLISHED=${VERSION_PUBLISHED%_all.deb}
fi''')
    credential = Path('/etc/dylathleen/github-token')
    credential.parent.mkdir(exist_ok=True)
    with credential.open('x') as output:
        credential.chmod(0o600)
        output.write('test-credential')
    try:
        response = MagicMock(status_code=200)
        response.iter_content.return_value = [b'{"assets":[{"browser_download_url":"https://github.com/example/test/tool_98.0_all.deb"}]}']
        with patch.object(checks.requests.Session, 'get') as get:
            get.return_value.__enter__.return_value = response
            checks.refresh(inventory.inventory(inventory.load()))
            get.assert_called_once()
            call = get.call_args
            assert call.args == ('https://api.github.com/repos/example/test/releases/latest',)
            assert call.kwargs['headers']['Authorization'] == 'Bearer test-credential'
            assert not call.kwargs['allow_redirects']
        assert inventory.load()['updates']['debget:dylathleen'] == '98.0'
        assert 'test-credential' not in inventory.CACHE.read_text()
    finally:
        credential.unlink()


def cached_upgrades(fixtures, folder, base, public_updates):
    name = 'dylath-test-cache'
    releases = [fixtures.build(folder, name, f'{number}.0') for number in (1, 2, 3)]
    subprocess.run(['dpkg', '-i', releases[0]], check=True)
    fixtures.STATE.write_text(f'{name} 1 website\n')
    metadata = folder / 'latest.txt'
    recipe = fixtures.RECIPES / name
    recipe.write_text(fixtures.FIXTURE.split('VERSION_PUBLISHED=', 1)[0] + f'get_website "{base}/{metadata.name}"\n'
                      'URL=$(cat "${CACHE_FILE}")\nVERSION_PUBLISHED=${URL##*-}\nVERSION_PUBLISHED=${VERSION_PUBLISHED%.deb}\n')
    cache = Path('/var/cache/deb-get') / f'{name}.html'
    untouched = cache.with_name('dylath-test-unrelated-release.html')
    cache.parent.mkdir(exist_ok=True)
    untouched.write_text('outside the requested packages')
    indexes = {p: p.stat().st_mtime_ns for p in Path('/var/lib/apt/lists').iterdir() if p.is_file()}

    for action, before, after in (('upgrade-one', 1, 2), ('upgrade', 2, 3)):
        stale = f'{base}/{releases[before - 1].name}\n'
        current = f'{base}/{releases[after - 1].name}\n'
        metadata.write_text(current)
        cache.write_text(stale)
        # The native cache can look recent even though its contents are old.
        timestamp = time.time() + 60
        os.utime(cache, (timestamp, timestamp))
        cached_mtime = cache.stat().st_mtime_ns
        report = public_updates()
        key = 'debget:' + name
        assert report['updates'][key] == f'{after}.0' and key not in report['stale'], report
        assert cache.read_text() == stale and cache.stat().st_mtime_ns == cached_mtime

        request = {'operation': 'native', 'action': action, 'packages': [name] if action == 'upgrade-one' else []}
        plans = []
        backend.debget(request, '', Watcher(), lambda plan: plans.append(plan) or True)
        assert plans and name in plans[0] and fixtures.version(name) == f'{after}.0', plans
        assert cache.read_text() == current
        try:
            backend.debget(request, '', Watcher(), lambda _: True)
        except OSError as error:
            expected = f'{name} was not upgraded' if action == 'upgrade-one' else 'No registered deb-get package was upgraded'
            assert expected in str(error), error
        else:
            raise AssertionError('An unchanged dpkg version was reported as an upgrade')
        assert fixtures.version(name) == f'{after}.0'

    assert untouched.read_text() == 'outside the requested packages'
    assert {p: p.stat().st_mtime_ns for p in Path('/var/lib/apt/lists').iterdir() if p.is_file()} == indexes
    print('Fresh background data, a stale native cache, selected and bulk upgrades, and unchanged dpkg versions verified.')


def upgrade_debget(fixtures, previous, candidate):
    """Exercise the upstream DEBs with deterministic local recipes and downloads."""
    repo = fixtures.ROOT / '01-main.repo'
    repo.write_text('file:///unused\nfixture\n')
    fixtures.DOWNLOADED.mkdir(exist_ok=True)
    (fixtures.DOWNLOADED / 'fixture').write_text(fixtures.FIXTURE)
    subprocess.run(['dpkg', '-i', previous], check=True)
    assert fixtures.version('deb-get') == '0.4.7-1'
    fixtures.test_supported_cache()
    with TemporaryDirectory() as root:
        folder = Path(root)
        tool = 'dylath-test-after-upgrade'
        old = fixtures.build(folder, tool)
        new = fixtures.build(folder, tool, '2.0')
        native = folder / Path(candidate).name
        shutil.copyfile(candidate, native)
        subprocess.run(['dpkg', '-i', old], check=True)
        server = ThreadingHTTPServer(('127.0.0.1', 0), partial(SimpleHTTPRequestHandler, directory=root))
        Thread(target=server.serve_forever, daemon=True).start()
        try:
            def recipe_for(path, published):
                return fixtures.FIXTURE.replace('VERSION_PUBLISHED=1.0', 'VERSION_PUBLISHED=' + published).replace(
                    'https://example.invalid/fixture.deb', f'http://127.0.0.1:{server.server_port}/{path.name}')

            def operation(action, name, confirm):
                return backend.debget({'operation': 'native', 'action': action, 'packages': [name]},
                                      '', Watcher(), confirm)

            def public_updates():
                code = ('import json; from dylathleen.daemon.client import refresh; '
                        'data, warning = refresh(True); assert not warning, warning; print(json.dumps(data))')
                return json.loads(subprocess.check_output(
                    ['runuser', '-u', 'nobody', '--', '/usr/bin/env', 'PYTHONPATH=/usr/lib/dylathleen',
                     sys.executable, '-c', code], text=True))

            (fixtures.RECIPES / 'deb-get').write_text(recipe_for(native, '0.4.8'))
            recipe = fixtures.RECIPES / tool
            source = recipe_for(new, '2.0')
            recipe.write_text(source)
            fixtures.STATE.write_text(f'deb-get 1 direct\n{tool} 1 direct\n')
            expected_key = 'debget:' + tool
            report = public_updates()
            assert report['updates'][expected_key] == '2.0' and expected_key not in report['stale'], report
            assert report['updates']['debget:deb-get'] == '0.4.8', report
            plans = []
            operation('upgrade-one', 'deb-get', lambda plan: plans.append(plan) or True)
            assert plans and 'deb-get' in plans[0] and fixtures.version('deb-get') == '0.4.8', plans
            report = public_updates()
            assert report['updates'][expected_key] == '2.0' and expected_key not in report['stale'], report
            assert 'debget:deb-get' not in report['updates'] and 'debget:deb-get' not in report['stale'], report

            # A native call using an absolute APT path must still be blocked.
            commands = ('update -o Dir::Etc::sourcelist=/dev/null -o Dir::Etc::sourceparts=-',
                        f'-y remove {tool}')
            for command in commands:
                recipe.write_text(source + f'\n/usr/bin/apt-get {command} || true\n')
                try:
                    operation('show', tool, lambda _: False)
                except OSError as error:
                    assert 'through the deb-get transaction guard' in str(error), error
                else:
                    raise AssertionError('Direct APT command was accepted')
                assert fixtures.version(tool) == '1.0'
            recipe.write_text(source)
            plans.clear()
            operation('upgrade-one', tool, lambda plan: plans.append(plan) or True)
            assert plans and tool in plans[0] and fixtures.version(tool) == '2.0', plans
            fixtures.test_supported_cache()
            cached_upgrades(fixtures, folder, f'http://127.0.0.1:{server.server_port}', public_updates)
            print('Public checks on both upstream versions, deb-get self-upgrade and a subsequent guarded upgrade verified.')
        finally:
            server.shutdown()
            server.server_close()


def relocated_bin_check():
    from dylathleen.daemon import checks
    from tests.gems.bin.test_integration import ReleaseHandler
    binary = Path('/usr/local/bin/bin')
    server = ThreadingHTTPServer(('127.0.0.1', 0), ReleaseHandler)
    server.base = f'http://127.0.0.1:{server.server_port}'
    server.latest = 'v2.0.0'
    server.fail_checks = False
    Thread(target=server.serve_forever, daemon=True).start()
    try:
        # Hosted runners may give their account write access to /opt.
        # Use the daemon's root-controlled state directory for the fixture.
        with TemporaryDirectory(dir='/var/lib/dylathleen') as root, noexec_directory() as folder:
            directory = Path(root)
            directory.chmod(0o755)
            relocated = directory / 'bin'
            fixture_binary = binary.with_name('dylathleen-test-bin')
            binary.rename(fixture_binary)
            try:
                # The native binary talks to the fixture release API. No host
                # network credentials or caller-defined PATH enter the service.
                relocated.write_text(f'#!/bin/sh\nexport GHES_BASE_URL={server.base}/ GHES_UPLOAD_URL={server.base}/ '
                                     f'GHES_AUTH_TOKEN=fixture\nexec {fixture_binary} "$@"\n')
                relocated.chmod(0o755)
                key = '/usr/local/bin/tool'
                entries = {str(relocated): {'pinned': True}, key: {'path': key, 'version': 'v1.0.0',
                           'provider': 'github', 'url': 'https://github.com/example/tool/releases/tag/v1.0.0'}}
                data = {'bins': entries}
                checks.snapshot(data, folder)
                selected = checks.installed_bin(entries)
                assert selected == relocated, f'Expected relocated bin {relocated}, found {selected}'
                report = checks.isolated_checks(data, folder)
                assert report == {'updates': {'bin:' + key: 'v2.0.0'}, 'stale': []}, report
            finally:
                fixture_binary.rename(binary)
    finally:
        server.shutdown()
        server.server_close()


def check_lifecycle(candidate, settings, before):
    timer = 'dylathleen-refresh.timer'
    subprocess.run(['dpkg', '-i', candidate], check=True)
    assert subprocess.run(['systemctl', 'is-enabled', '--quiet', timer]).returncode != 0
    service = 'dylathleend.service'
    deadline = time.monotonic() + 90
    while subprocess.run(['systemctl', 'is-active', '--quiet', service]).returncode == 0:
        if time.monotonic() > deadline:
            raise AssertionError('Daemon did not exit after the idle timeout')
        time.sleep(2)
    subprocess.run(['systemctl', 'mask', '--runtime', service], check=True)
    try:
        data, warning = refresh(False)
        assert warning and 'debget' in data
    finally:
        subprocess.run(['systemctl', 'unmask', '--runtime', service], check=True)
    subprocess.run(['dpkg', '--purge', 'dylathleen'], check=True)
    assert settings.read_bytes() == before
    assert not Path('/var/lib/dylathleen/inventory.json').exists()
    subprocess.run(['dpkg', '-i', candidate], check=True)
    assert settings.read_bytes() == before
    subprocess.run(['systemctl', 'is-enabled', '--quiet', timer], check=True)
    data, warning = refresh(False)
    assert not warning and 'debget' in data


def check_timer_while_busy():
    api = interface()
    before = backend.load().get('checked', 0)
    active, descriptor = api.Recipe('backups', 'fixture', '', '', '', signature='sssss')
    with socket.socket(fileno=descriptor.take()) as peer:
        service = 'dylathleen-refresh.service'
        subprocess.run(['systemctl', 'start', service], check=True)
        result = subprocess.check_output(['systemctl', 'show', '-p', 'Result', '--value', service], text=True)
        assert result.strip() == 'success', result
        queued = api.Refresh(False, signature='b')
        assert queued != active and api.GetOperation(queued, signature='u')[1] == 'queued'
        assert api.GetOperation(active, signature='u')[1] == 'running'
        peer.sendall(b'\n')
        with peer.makefile('r') as result:
            assert any('backups' in line for line in result)
    wait(api, active)
    wait(api, queued)
    assert backend.load().get('checked', 0) > before
    print('The systemd refresh service queued an online check while the daemon was busy.')


def main(previous, candidate, previous_debget, candidate_debget):
    assert os.geteuid() == 0 and os.environ['DYLATHLEEN_TEST_VM'] == '1'
    spec = importlib.util.spec_from_file_location('fixtures', Path(__file__).with_name('check-debget.py'))
    fixtures = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fixtures)
    expected = subprocess.check_output(['dpkg-deb', '-f', candidate, 'Version'], text=True).strip()
    settings = Path('/home/tester/.config/dylathleen/debget.json')
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text('{"include_unsupported":true,"refresh_interval":15}')
    before = settings.read_bytes()
    subprocess.run(['dpkg', '-i', previous], check=True)
    assert version() != expected
    with TemporaryDirectory() as root:
        folder = Path(root)
        package = Path(candidate).read_bytes()
        link = folder / ('dylathleen-' + hashlib.sha256(package).hexdigest()[:16] + '.deb')
        link.write_bytes(package)
        server = ThreadingHTTPServer(('127.0.0.1', 0), partial(SimpleHTTPRequestHandler, directory=root))
        Thread(target=server.serve_forever, daemon=True).start()
        try:
            fixtures.RECIPES.mkdir(parents=True, exist_ok=True)
            recipe = fixtures.RECIPES / 'dylathleen'
            source = fixtures.FIXTURE.replace('1.0', expected).replace('https://example.invalid/fixture.deb',
                                      f'http://127.0.0.1:{server.server_port}/{link.name}')
            recipe.write_text(source)
            fixtures.STATE.write_text('dylathleen 1 direct\n')
            subprocess.run(['dpkg', '-i', candidate], check=True)
            assert version() == expected and settings.read_bytes() == before
            # The candidate must have shown a real plan and honored a rejection
            # on a machine where /run may be mounted noexec.
            calls = []
            try:
                backend.debget({'operation': 'native', 'action': 'reinstall', 'packages': ['dylathleen']},
                               '', Watcher(), lambda plan: calls.append(plan) or False)
            except Cancelled:
                pass
            assert calls and 'dylathleen' in calls[0]
            # Use the candidate's actual maintainer scripts and payload for a
            # version-changing self-upgrade while the initiating client exits.
            tree = folder / 'upgrade'
            subprocess.run(['dpkg-deb', '-R', candidate, tree], check=True)
            control = tree / 'DEBIAN/control'
            next_version = expected + '+fixture1'
            control.write_text(control.read_text().replace('Version: ' + expected + '\n',
                                                            'Version: ' + next_version + '\n'))
            upgraded = folder / 'dylathleen-upgrade.deb'
            subprocess.run(['dpkg-deb', '-b', tree, upgraded], check=True)
            recipe.write_text(source.replace(expected, next_version).replace(link.name, upgraded.name))
            detached_upgrade()
            assert version() == next_version and settings.read_bytes() == before
        finally:
            server.shutdown()
            server.server_close()
    guard_failures()
    relocated_bin_check()
    indexes = [p for p in Path('/var/lib/apt/lists').glob('*') if p.is_file()]
    baseline = {p: hashlib.sha256(p.read_bytes()).digest() for p in
                (fixtures.STATE, Path('/var/lib/dpkg/status'), *Path('/etc/apt').rglob('*.list'), *indexes)}
    recipe.write_text(source.replace('VERSION_PUBLISHED=' + expected, '''
if [ "$(id -u)" -gt 0 ] && [ ! -w /etc/deb-get/installed ] && [ ! -w /var/lib/dpkg/status ]; then
    VERSION_PUBLISHED=99.0
fi'''))
    data, warning = refresh(True)
    assert not warning and data['updates']['debget:dylathleen'] == '99.0', (data, warning)
    assert all(hashlib.sha256(p.read_bytes()).digest() == digest for p, digest in baseline.items())
    recipe.write_text(source + '\nVERSION_PUBLISHED=""\n')
    data, _ = refresh(True)
    assert data['updates']['debget:dylathleen'] == '99.0' and 'debget:dylathleen' in data['stale']
    upgrade_debget(fixtures, previous_debget, candidate_debget)
    fixtures.STATE.write_text('dylathleen 1 github\n')
    authenticated_check(recipe, source)
    fixtures.STATE.write_text('')
    data, _ = refresh(False)
    assert 'dylathleen' not in data['debget'] and not data['updates']
    api = interface()
    for minutes in (15, 0):
        wait(api, api.ConfigureTimer(minutes, signature='u'))
        enabled = subprocess.run(['systemctl', 'is-active', '--quiet', 'dylathleen-refresh.timer']).returncode == 0
        assert enabled == bool(minutes)
    check_lifecycle(candidate, settings, before)
    check_timer_while_busy()
    print('Package purge/reinstall and idle exit verified.')
    print('Upgrade, detached version-changing self-upgrade, isolated native check, stale cache, CLI changes and timer verified.')


if __name__ == '__main__':
    main(*sys.argv[1:])
