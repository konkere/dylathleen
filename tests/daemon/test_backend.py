import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

from dylathleen.commons import update_schedule
from dylathleen.daemon import checks, client, inventory, timer
from dylathleen.daemon.operations import allowed_source, destination
from dylathleen.daemon.service import Backend


class CacheTest(unittest.TestCase):
    def test_offline_service_retains_snapshot(self):
        data = {'bins': {'/opt/bin/tool': {'version': '1'}}}
        with patch.object(client, 'interface', side_effect=OSError), patch.object(client, 'load', return_value=data):
            result, warning = client.refresh(True)
        self.assertIs(result, data)
        self.assertTrue(warning)

    def test_withdrawn_recipe_is_excluded_but_missing_apt_and_published_versions_fail(self):
        from collections import defaultdict
        from dylathleen.gems.debget.controller import DebGetManager
        data = {'debget': {name: ['1', 'installed', method] for name, method in
                           [('gone', 'direct'), ('active', 'direct'), ('aptpkg', 'apt')]},
                'updates': {'debget:gone': '3'}, 'bins': {}}
        recipes = {'active': [inventory.catalogue.Recipe('active', '99-local', 'VERSION_PUBLISHED=2')]}
        manager = DebGetManager(Mock(i18n=defaultdict(str)))
        with tempfile.TemporaryDirectory() as tmp, patch.object(checks, "ROOT", Path(tmp)):
            with (patch.object(checks, 'TemporaryDirectory', side_effect=lambda **kw: tempfile.TemporaryDirectory(dir=tmp)),
                  patch.object(checks, 'check_native_paths'), patch.object(checks, 'secure', return_value=False),
                  patch.object(checks, 'inventory', return_value=data), patch.object(checks, 'persist'),
                  patch.object(checks, 'seed', return_value=(set(), set())),
                  patch.object(checks, 'isolated_checks') as worker,
                  patch.object(inventory.catalogue, 'read_catalogue', return_value=recipes),
                  patch.object(inventory.catalogue, 'machine', return_value=('amd64', 'jammy', 'ubuntu'))):
                worker.return_value = {'updates': {'debget:active': '2'}, 'stale': []}
                checks.refresh(data)
                self.assertEqual({'active', 'aptpkg'}, set(worker.call_args.args[0]['debget']))
                self.assertEqual(['debget:gone'], data['unsupported'])
                self.assertEqual(['active'], [p.id for p in manager.list_updates_from_snapshot(True, data)])
                self.assertFalse(manager.update_check_status().incomplete)
                self.assertEqual('no_recipe', manager.update_check_status().issues[0]['reason'])
                data['checked'] = 0
                worker.return_value = {'updates': {}, 'stale': ['debget:active', 'debget:aptpkg']}
                checks.refresh(data)
                manager.list_updates_from_snapshot(True, data)
                status = manager.update_check_status()
                self.assertTrue(status.incomplete)
                self.assertEqual({'active', 'aptpkg'}, {i['id'] for i in status.issues if i['status'] == 'error'})

    def test_bin_pins_in_both_scopes_do_not_suppress_other_results_or_failures(self):
        from collections import defaultdict
        from dylathleen.gems.bin.controller import BinManager
        manager = BinManager(Mock(i18n=defaultdict(str)))
        manager.launcher = Mock()
        manager.registries[False] = Mock()
        entries = {'/opt/tool': {'version': '1'}, '/opt/pin': {'version': '1', 'pinned': True}}
        manager.registries[False].read.return_value = {'bins': entries}
        data = {'bins': entries, 'updates': {'bin:/opt/tool': '2'}, 'stale': ['bin:/opt/pin']}
        with (tempfile.TemporaryDirectory() as tmp, patch('dylathleen.gems.bin.controller.is_root', return_value=False),
              patch.object(manager, '_command') as command, patch.object(client, 'refresh', return_value=(data, ''))):
            manager.check_cache = Path(tmp) / 'cache'
            check = command.return_value.__enter__.return_value.check
            check.return_value = SimpleNamespace(version='2')
            self.assertEqual({'user:/opt/tool', 'system:/opt/tool'},
                             {p.id for p in manager.list_updates(True)})
            check.assert_called_once()
            status = manager.update_check_status()
            self.assertFalse(status.incomplete)
            self.assertEqual({'system', 'user'}, {i['scope'] for i in status.issues if i['status'] == 'pinned'})
            data['stale'].append('bin:/opt/tool')
            manager.list_updates_from_snapshot(True, data)
            self.assertTrue(manager.update_check_status().incomplete)
            manager.check_cache.unlink()
            check.side_effect = OSError('unavailable')
            data['stale'].clear()
            self.assertEqual(['system:/opt/tool'], [p.id for p in manager.list_updates(True)])
            self.assertTrue(manager.update_check_status().incomplete)

    def test_external_removal_and_changed_version(self):
        data = {'bins': {}, 'debget': {'tool': ['1', 'installed', 'github'], 'removed': ['4', 'installed', 'direct']},
                'updates': {'debget:tool': '2', 'debget:removed': '5'}}
        with patch.object(inventory.registry, 'transact', return_value={'bins': {}}), patch.object(inventory, 'secure'), \
                patch.object(inventory.catalogue, 'registered', return_value={'tool': 'github'}), \
                patch.object(inventory.catalogue, 'installed_versions', return_value={'tool': ('3', 'installed')}):
            result = inventory.inventory(data)
        self.assertEqual(result['debget'], {'tool': ['3', 'installed', 'github']})
        self.assertEqual(result['updates'], {})
        self.assertEqual(result['stale'], ['debget:tool'])

    def test_user_and_system_bin_rows_remain_independent(self):
        from dylathleen.gems.bin.controller import BinManager
        key = '/usr/local/bin/tool'
        local = {key: {'path': key, 'version': '1'}}
        public = {'bins': {key: {'path': key, 'version': '2'}}, 'updates': {'bin:' + key: '3'}}
        manager = BinManager(SimpleNamespace(i18n={'bin.scope.user': 'user', 'bin.scope.system': 'system',
                                                   'bin.check_failed': 'stale'}, logger=Mock()))
        manager.registries[False] = Mock()
        manager.registries[False].read.return_value = {'bins': local}
        manager.launcher = Mock()
        with patch('dylathleen.gems.bin.controller.is_root', return_value=False), \
                patch.object(client, 'refresh', return_value=(public, 'Service unavailable')):
            rows = manager._applications()
        self.assertEqual([(r.id, r.version, r.latest_version) for r in rows],
                         [('user:' + key, '1', '1'), ('system:' + key, '2', '3')])
        self.assertFalse(any(row.description for row in rows))
        self.assertIsNone(rows[0].update_error)
        self.assertEqual('Service unavailable', rows[1].get_update_check_message())
        self.assertIn('stale', rows[1].get_name_tooltip())

    def test_system_updates_match_inventory_and_tray_with_pins_and_removed_rows(self):
        from collections import defaultdict
        from dylathleen.gems.bin.controller import BinManager
        from dylathleen.gems.debget.controller import DebGetManager
        from dylathleen.view.core.config import CoreConfigManager
        from dylathleen.view.core.controller import GenericSoftwareManager

        path = '/usr/local/bin/tool'
        pinned = path + '-pin'
        snapshot = {'bins': {path: {'path': path, 'version': '1'},
                             pinned: {'path': pinned, 'version': '1', 'pinned': True}},
                    'debget': {'direct': ['1', 'installed', 'github'],
                               'leftover': ['1', 'config-files', 'direct']},
                    'updates': {'bin:' + path: '2', 'bin:' + pinned: '2',
                                'debget:direct': '2', 'debget:leftover': '2', 'debget:removed': '9'},
                    'stale': ['bin:' + path, 'debget:direct']}
        context = Mock(i18n=defaultdict(str), is_internet_available=lambda: False)
        bin_manager, debget = BinManager(context), DebGetManager(context)
        bin_manager.launcher = debget.launcher = Mock()
        config = CoreConfigManager().get_default_config()
        generic = GenericSoftwareManager([bin_manager, debget], context, config)
        with tempfile.TemporaryDirectory() as folder, \
                patch('dylathleen.gems.bin.controller.is_root', return_value=True), \
                patch.object(bin_manager, 'can_work', return_value=(True, None)), \
                patch.object(debget, 'can_work', return_value=(True, None)), \
                patch('dylathleen.gems.debget.controller.catalogue.read_catalogue', return_value={}), \
                patch('dylathleen.gems.debget.controller.catalogue.machine', return_value=('amd64', 'jammy', 'ubuntu')), \
                patch('dylathleen.gems.debget.controller.catalogue.installed_files', return_value=()), \
                patch.object(client, 'refresh', return_value=(snapshot, '')) as refresh:
            bin_manager.check_cache = Path(folder) / 'bin-cache.json'
            installed = {(row.id, row.latest_version) for row in generic.read_installed().installed if row.update}
            expected = {('system:' + path, '2'), ('direct', '2')}
            self.assertEqual(installed, expected)
            refresh.reset_mock()
            tray = generic.list_updates(system_snapshot=snapshot)
            self.assertEqual({(row.id, row.version) for row in tray}, expected)
            refresh.assert_not_called()
            self.assertEqual({(row.id, row.version) for row in generic.list_updates()}, expected)
            self.assertTrue(all(call.args == (False,) for call in refresh.call_args_list))
            snapshot['updates'] = {}
            self.assertEqual(generic.list_updates(system_snapshot=snapshot), [])

    def test_registry_failure_preserves_entries(self):
        with patch.object(inventory.registry, 'transact', side_effect=ValueError):
            data = inventory.inventory({'bins': {'key': {'version': '1'}}})
        self.assertIn('key', data['bins'])
        self.assertIn('bin', data['errors'])

    def test_public_registry_omits_credentials_and_extensions(self):
        result = inventory.public_entry({'path': '/opt/bin/app', 'token': 'private',
                                         'url': 'https://example.org/file?token=secret'})
        self.assertEqual(result, {'path': '/opt/bin/app'})

    def test_registered_provider_keeps_its_origin(self):
        previous = 'https://releases.example.org/v1/tool'
        self.assertTrue(allowed_source('https://releases.example.org/v2/tool', previous))
        self.assertFalse(allowed_source('https://other.example.org/v2/tool', previous))
        self.assertFalse(allowed_source(previous, None))
        insecure = previous.replace('https://', 'http://')
        self.assertFalse(allowed_source(insecure, insecure))
        self.assertFalse(allowed_source('https://github.com/new/tool', 'https://github.com/old/tool'))
        self.assertFalse(allowed_source(previous + '?token=private', previous))
        gitlab = 'https://gitlab.com/group/subgroup/project/-/releases/'
        self.assertTrue(allowed_source(gitlab + 'v2', gitlab + 'v1'))
        self.assertFalse(allowed_source(gitlab.replace('/project/', '/other/') + 'v2', gitlab + 'v1'))

    def test_disallowed_install_directory(self):
        with self.assertRaises(ValueError):
            destination('/etc')
        self.assertEqual(destination('/opt/apps/bin'), Path('/opt/apps/bin'))

    def test_github_seed_shared_without_forwarding_credentials(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            token = folder / 'token'
            token.write_text('fixture')
            token.chmod(0o600)
            response = Mock(status_code=200)
            response.iter_content.return_value = [json.dumps({'assets': [
                {'browser_download_url': 'https://github.com/example/app/app_2_all.deb'}]}).encode()]
            release_cache = folder / 'releases.json'
            with patch.object(checks, 'secure', side_effect=lambda path, **_: path.exists()), \
                    patch.object(checks, 'GITHUB_TOKEN', token), patch.object(checks, 'RELEASE_CACHE', release_cache), \
                    patch.object(checks.requests.Session, 'get') as get:
                get.return_value.__enter__.return_value = response
                self.assertEqual(checks.seed(folder, {'tool': ('Example/App', 'latest'),
                                                      'tool2': ('example/app', 'latest')}), (set(), set()))
                get.assert_called_once()
                self.assertFalse(get.call_args.kwargs['allow_redirects'])
                self.assertEqual(get.call_args.kwargs['headers']['Authorization'], 'Bearer fixture')
            self.assertEqual(release_cache.stat().st_mode & 0o777, 0o600)
            self.assertNotIn('fixture', release_cache.read_text())
            for name in ('tool', 'tool2'):
                file = folder / (name + '.json_extract')
                self.assertIn('app_2_all.deb', file.read_text())
                self.assertNotIn('fixture', file.read_text())
                self.assertEqual(file.with_suffix('.json_extract.mode').read_text(), 'latest|0\n')

    def test_github_seed_uses_native_default_mode_and_skips_empty_extracts(self):
        response = Mock(status_code=200, headers={})
        release = {'assets': [{'browser_download_url': 'https://github.com/example/app/releases/download/2/app_2.deb'}]}
        response.iter_content.side_effect = [[json.dumps([release]).encode()], [b'[]']]
        session = MagicMock()
        session.get.return_value.__enter__.return_value = response
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            unavailable, fallback, _ = checks.fetch_releases(session, folder, {'app': ('example/app', None),
                                                                                'empty': ('example/empty', 'latest')},
                                                             {}, {})
            self.assertEqual(unavailable, {'debget:empty'})
            self.assertFalse(fallback)
            self.assertTrue((folder / 'app.json_extract').stat().st_size)
            self.assertEqual((folder / 'app.json_extract.mode').read_text(), '|0\n')
            self.assertFalse(list(folder.glob('empty.*')))

    def test_rate_limit_uses_only_matching_cached_endpoints(self):
        response = Mock(status_code=403, headers={'X-RateLimit-Remaining': '0'})
        session = MagicMock()
        session.get.return_value.__enter__.return_value = response
        endpoint = 'https://api.github.com/repos/example/app/releases/latest'
        other = 'https://api.github.com/repos/example/other/releases'
        saved = {endpoint: [1, 'cached latest'], other: [1, 'cached default']}
        projects = {'latest': ('example/app', 'latest'), 'same': ('example/app', 'latest'),
                    'default': ('example/app', None), 'other': ('example/other', None)}
        with tempfile.TemporaryDirectory() as tmp, patch.object(checks.time, 'time', return_value=600):
            folder = Path(tmp)
            unavailable, fallback, retained = checks.fetch_releases(session, folder, projects, {}, saved)
            self.assertEqual(unavailable, {'debget:default'})
            self.assertEqual(fallback, {'debget:latest', 'debget:same', 'debget:other'})
            self.assertEqual(retained, saved)
            self.assertEqual((folder / 'other.json_extract').read_text(), 'cached default')
            self.assertFalse((folder / 'default.json_extract').exists())
        session.get.assert_called_once()
        self.assertEqual(session.get.call_args.kwargs['headers'], {})

    def test_github_refresh_recovers_from_cold_failure_and_external_rollback(self):
        def worker(data, folder):
            self.assertEqual(set(data['debget']), {'sunflower'})
            self.assertEqual([p.name for p in (folder / 'cache').iterdir() if p.suffix != '.mode'],
                             ['sunflower.json_extract'])
            url = json.loads('{' + (folder / 'cache/sunflower.json_extract').read_text() + '}')['browser_download_url']
            version = url.rsplit('/', 1)[1].split('_')[1]
            installed, _, _ = data['debget']['sunflower']
            return {'updates': {key: version} if checks.newer(version, installed) else {}, 'stale': []}

        def response(version=None):
            if version is None:
                return MagicMock(status_code=403, headers={'X-RateLimit-Remaining': '0'})
            url = f'https://github.com/example/app/releases/download/{version}/sunflower_{version}_all.deb'
            reply = MagicMock(status_code=200, headers={})
            reply.iter_content.return_value = [json.dumps({'assets': [{'browser_download_url': url}]}).encode()]
            return reply

        key = 'debget:sunflower'
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            release_cache, token = root / 'releases.json', root / 'token'
            (root / 'installed').write_text('sunflower 1 github\n')
            recipes = {'sunflower': [SimpleNamespace(repo='99-local', deprecated=False,
                                                    text='get_github_releases example/app latest\n')]}
            with (patch.object(checks, 'ROOT', root),
                  patch.object(checks, 'check_native_paths'),
                  patch.object(checks, 'secure', side_effect=lambda path, **_: path.exists()),
                  patch.object(checks, 'GITHUB_TOKEN', token),
                  patch.object(checks, 'RELEASE_CACHE', release_cache),
                  patch.object(checks, 'TemporaryDirectory',
                               side_effect=lambda dir, **kwargs: tempfile.TemporaryDirectory(
                                   dir=root if dir == '/run' else dir, **kwargs)),
                  patch.object(checks.time, 'time', return_value=600) as clock,
                  patch.object(checks, 'persist') as persist,
                  patch.object(checks, 'isolated_checks', side_effect=worker) as run_worker,
                  patch.object(checks.requests.Session, 'get') as get,
                  patch.object(inventory, 'secure'),
                  patch.object(inventory.registry, 'transact', return_value={'bins': {}}),
                  patch.object(inventory.catalogue, 'read_catalogue', return_value=recipes),
                  patch.object(inventory.catalogue, 'registered', return_value={'sunflower': 'github'}),
                  patch.object(inventory.catalogue, 'installed_versions',
                               return_value={'sunflower': ('0.7.65', 'installed')}) as installed):
                get.return_value.__enter__.side_effect = [response(), response('0.7.65'), response(), response('0.7.65')]
                data = inventory.inventory({})
                checks.refresh(data)
                self.assertEqual((data['updates'], data['stale']), ({}, [key]))
                self.assertFalse(release_cache.exists())
                run_worker.assert_not_called()
                self.assertEqual(get.call_args.kwargs['headers'], {})

                token.write_text('fixture')
                token.chmod(0o600)
                clock.return_value += checks.CHECK_TTL
                checks.refresh(data)
                self.assertEqual((data['updates'], data['stale']), ({}, []))
                self.assertEqual(get.call_args.kwargs['headers'], {'Authorization': 'Bearer fixture'})
                metadata = release_cache.read_bytes()

                # The installation changed but the endpoint data is still fresh.
                installed.return_value = {'sunflower': ('0.6.64', 'installed')}
                data = inventory.inventory(data)
                checks.refresh(data)
                self.assertEqual((data['updates'], data['stale']), ({key: '0.7.65'}, []))
                self.assertEqual(get.call_count, 2)

                installed.return_value = {'sunflower': ('0.7.65', 'installed')}
                data = inventory.inventory(data)
                checks.refresh(data)
                self.assertEqual((data['updates'], data['stale']), ({}, []))

                # Another external rollback arrives after the endpoint TTL.
                clock.return_value += checks.CHECK_TTL
                installed.return_value = {'sunflower': ('0.6.64', 'installed')}
                data = inventory.inventory(data)
                self.assertEqual(data['updates'], {})
                checks.refresh(data)
                self.assertEqual((data['updates'], data['stale']), ({key: '0.7.65'}, [key]))
                self.assertEqual(release_cache.read_bytes(), metadata)
                checks.refresh(data)
                self.assertEqual(get.call_count, 3)

                token.unlink()
                clock.return_value += checks.CHECK_TTL
                checks.refresh(data)
                self.assertEqual((data['updates'], data['stale']), ({key: '0.7.65'}, []))
                self.assertEqual(get.call_count, 4)
                self.assertEqual(get.call_args.kwargs['headers'], {})
                self.assertEqual(persist.call_args.args[0], data)


class TimerTest(unittest.TestCase):
    def test_denial_is_reported_without_waiting_for_a_job(self):
        api = Mock()
        with patch.object(client, 'interface', return_value=api), \
                patch.object(client, '_authorized_call', side_effect=client.AuthorizationDenied('Denied')), \
                patch.object(client, 'wait') as wait:
            with self.assertRaises(client.AuthorizationDenied):
                client.configure_timer(15)
        wait.assert_not_called()

    def test_failure_after_writing_override_restores_previous_state(self):
        with tempfile.TemporaryDirectory() as path:
            dropin = Path(path) / 'interval.conf'
            before = '[Timer]\nOnUnitActiveSec=90min\n'
            dropin.write_text(before)
            with patch.object(timer, 'DROP_IN', dropin), patch.object(timer, 'secure', return_value=True), \
                    patch.object(timer, 'timer_state', side_effect=['enabled', 'active']), \
                    patch.object(timer, '_systemctl', side_effect=[None, None, subprocess.CalledProcessError(1, 'restart'),
                                                                   None, None, None]) as ctl:
                with self.assertRaises(subprocess.CalledProcessError):
                    timer.configure(15)
            self.assertEqual(before, dropin.read_text())
            self.assertEqual(('restart', update_schedule.TIMER), ctl.call_args.args)

    def test_local_default_ignores_the_previous_tray_only_setting(self):
        from dylathleen.view.core.config import CoreConfigManager
        config = CoreConfigManager()
        with patch.object(config, 'read_config', return_value={'updates': {'check_interval': 5}}):
            self.assertEqual(60, config.local_update_interval())
        with patch.object(config, 'read_config', return_value={'updates': {'periodic_interval': 15}}):
            self.assertEqual(15, config.local_update_interval())



class OperationTest(unittest.TestCase):
    def test_refresh_queues_behind_a_failed_mutation_and_coalesces_online_request(self):
        backend = Backend.__new__(Backend)
        backend.active = backend.sequence = 1
        backend.jobs = {1: ('deb-get', 'running', '')}
        backend.want_online = False
        backend.queued_refresh = None
        backend.run_job = Mock()
        message = Mock(get_signature=lambda: 'b')

        self.assertEqual(backend.Refresh(False, message=message), 2)
        self.assertEqual(backend.Refresh(True, message=message), 2)
        self.assertEqual(backend.jobs[2], ('refresh', 'queued', ''))
        self.assertEqual(backend.active, 1)
        backend.run_job.assert_not_called()

        backend.finish(1, 'deb-get', 'failed', 'test failure')
        self.assertEqual(backend.jobs[1], ('deb-get', 'failed', 'test failure'))
        self.assertEqual(backend.jobs[2], ('refresh', 'running', ''))
        self.assertEqual(backend.active, 2)
        self.assertTrue(backend.want_online)
        self.assertIsNone(backend.queued_refresh)
        backend.run_job.assert_called_once_with(2, 'refresh', backend.refresh_inventory)

    def test_overlapping_check_and_transaction(self):
        backend = Backend.__new__(Backend)
        backend.active = 1
        backend.jobs = {1: ('refresh', 'running', '')}
        backend.want_online = False
        self.assertEqual(backend.Refresh(True, message=Mock(get_signature=lambda: 'b')), 1)
        with self.assertRaisesRegex(ValueError, 'running'):
            backend.start('bin', Mock())
