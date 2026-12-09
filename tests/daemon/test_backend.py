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
        self.assertIn('stale', rows[1].description)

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
            with patch.object(checks, 'secure', return_value=True), patch.object(checks, 'Path', return_value=token), \
                    patch.object(checks.requests.Session, 'get') as get:
                get.return_value.__enter__.return_value = response
                checks.seed(folder, {k: ('example/app', 'latest') for k in ('tool', 'tool2')})
                get.assert_called_once()
                self.assertFalse(get.call_args.kwargs['allow_redirects'])
                self.assertEqual(get.call_args.kwargs['headers']['Authorization'], 'Bearer fixture')
            for file in folder.glob('*.json_extract'):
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
            self.assertEqual(checks.fetch_releases(session, folder, {'app': ('example/app', None),
                                                                     'empty': ('example/empty', 'latest')}, {}),
                             {'debget:empty'})
            self.assertTrue((folder / 'app.json_extract').stat().st_size)
            self.assertEqual((folder / 'app.json_extract.mode').read_text(), '|0\n')
            self.assertFalse(list(folder.glob('empty.*')))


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
