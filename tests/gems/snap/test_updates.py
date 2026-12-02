import io
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from dylathleen.api.abstract.view import MessageType
from dylathleen.cli.controller import CLIManager
from dylathleen.gems.snap import ROOT_DIR
from dylathleen.gems.snap.controller import SnapManager
from dylathleen.gems.snap.snap import start_refresh
from dylathleen.view.core.config import CoreConfigManager
from dylathleen.view.core.controller import GenericSoftwareManager
from dylathleen.view.qt.commons import new_pkgs_info, update_info
from dylathleen.view.qt.view_model import PackageView
from dylathleen.view.util.translation import I18n, get_locale_keys


class SnapUpdatesTest(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        locale = get_locale_keys('en')[1]
        locale.update(get_locale_keys('en', str(Path(ROOT_DIR) / 'resources/locale'))[1])
        self.i18n = I18n('en', locale, 'en', {})
        self.context = Mock(i18n=self.i18n, is_internet_available=lambda: True)
        self.config = CoreConfigManager().get_default_config()
        self.snapd = Mock()
        self.snapd.list_only_apps.return_value = []
        self.chromium = {'name': 'chromium', 'id': 'browser', 'version': '157.0.8103.38', 'revision': '3600',
                         'type': 'app', 'status': 'active', 'tracking-channel': 'latest/stable'}
        self.gnome = {'name': 'gnome-46-2404', 'id': 'runtime', 'version': '0+git.b31ceab-sdk0+git.ef6f7e9',
                      'revision': '180', 'type': 'app', 'status': 'active', 'tracking-channel': 'latest/beta'}
        self.snapd.list_all_snaps.return_value = [self.chromium, self.gnome]
        self.snapd.available_updates.return_value = [
            {**self.chromium, 'version': '158.0.8127.88', 'revision': '3610'},
            {**self.gnome, 'revision': 184, 'channel': 'latest/stable'},  # valid channel fallback from snapd
            {'id': 'runtime', 'name': 'gnome-46-2404_other', 'revision': '999'},
        ]
        for name, value in (('SnapdClient', Mock(return_value=self.snapd)),
                            ('snap.is_installed', Mock(return_value=True)),
                            ('snap.launch_choices', Mock(return_value=())),
                            ('snapd.is_running', Mock(return_value=True))):
            patcher = patch('dylathleen.gems.snap.controller.' + name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def manager(self):
        snap = SnapManager(self.context)
        snap.configman.file_path = str(self.root / 'snap.yml')
        snap.update_cache.path = self.root / 'snap-updates.json'
        return snap

    def test_tray_and_installed_view_share_version_and_revision_updates_with_both_settings(self):
        for select_channel in (False, True):
            with self.subTest(select_channel=select_channel):
                tray = self.manager()
                tray.configman.save_config({'install_channel': select_channel})
                with redirect_stdout(io.StringIO()) as output, patch('dylathleen.cli.controller.load', return_value={}):
                    CLIManager(GenericSoftwareManager([tray], self.context, self.config)).list_updates('json', True, True)
                updates = json.loads(output.getvalue())['updates']
                gui = self.manager()
                self.assertEqual(select_channel, gui.configman.get_config()['install_channel'])
                rows = GenericSoftwareManager([gui], self.context, self.config).read_installed().installed
                annotated = [(pkg.name, pkg.latest_version, pkg.target_revision) for pkg in rows if pkg.update]
                self.assertEqual([(row['name'], row['version'], row['revision']) for row in updates], annotated)
                chromium, gnome = rows
                self.assertEqual(chromium.latest_version, '158.0.8127.88')
                self.assertEqual(gnome.version, gnome.latest_version)
                self.assertIn('revision 180 → 184', gnome.update_version_label(self.i18n))
                self.assertEqual(gnome.tracking, 'latest/beta')
                self.assertEqual(gui.get_info(gnome)['target_revision'], '184')
                view = PackageView(gnome, self.i18n)
                self.assertTrue(view.update_checked)
                info = new_pkgs_info()
                update_info(view, info)
                self.assertEqual(info['napp_updates'], 1)
        self.snapd.available_updates.assert_called_once_with()
        self.snapd.find_by_name.assert_not_called()

    def test_switching_tracking_channel_invalidates_candidates_without_changing_revision(self):
        manager = self.manager()
        manager.list_updates(True)
        self.chromium['tracking-channel'] = 'latest/edge'
        self.snapd.available_updates.return_value = [dict(self.chromium, version='159.0', revision='3620')]
        browser, runtime = manager.read_installed(None, internet_available=True).installed
        self.assertEqual((browser.tracking, browser.rev, browser.target_revision), ('latest/edge', '3600', '3620'))
        self.assertFalse(runtime.update)
        self.assertEqual(self.manager().list_updates(True)[0].revision, '3620')
        self.assertEqual(self.snapd.available_updates.call_count, 2)

    def test_already_installed_target_and_other_instances_are_excluded(self):
        self.chromium['revision'] = '3610'
        self.gnome['revision'] = '184'
        self.assertEqual(self.manager().list_updates(True), [])
        self.snapd.available_updates.assert_called_once()

    def test_overlapping_readers_reuse_the_same_store_request(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(self.manager().list_updates, True) for _ in range(2)]
        self.assertEqual(jobs[0].result(), jobs[1].result())
        self.snapd.available_updates.assert_called_once_with()

    def test_change_channel_uses_tracking_even_when_installed_release_is_from_a_fallback(self):
        manager = self.manager()
        pkg = manager._map_to_app({**self.gnome, 'channel': 'latest/stable'}, installed=True)
        self.snapd.find_by_name.return_value = [{'name': pkg.name, 'channels': {'latest/stable': {}, 'latest/beta': {}}}]
        watcher = Mock()
        self.assertEqual(manager._request_channel_installation(pkg, None, self.snapd, watcher, exclude_current=True),
                         'latest/stable')
        select, = watcher.request_confirmation.call_args.kwargs['components']
        self.assertEqual([opt.value for opt in select.options], ['latest/stable'])

    def test_exclusions_are_persisted_by_instance_and_applied_to_tray_and_refresh(self):
        manager = self.manager()
        models = manager.read_installed(None, internet_available=True).installed
        browser, runtime = models
        manager.ignore_update(browser)
        self.assertFalse(PackageView(browser, self.i18n).update_checked)
        self.assertEqual([row.name for row in self.manager().list_updates(True)], [runtime.name])
        other_reader = self.manager()
        other_browser = other_reader.read_installed(None, internet_available=False).installed[0]
        self.assertTrue(other_browser.is_update_ignored())
        requirements = manager.get_upgrade_requirements(models, None, Mock())
        with patch.object(manager, '_refresh', return_value=True) as refresh:
            watcher = Mock()
            self.assertTrue(manager.upgrade(requirements, None, watcher))
            refresh.assert_called_once_with((runtime.name,), None, watcher)
        other_reader.revert_ignored_update(other_browser)
        self.assertEqual(len(manager.list_updates(True)), 2)

    def test_refresh_tracks_snapd_completion_before_reloading_local_inventory(self):
        manager = self.manager()
        models = manager.read_installed(None, internet_available=True).installed
        self.snapd.change.side_effect = [
            {'ready': False, 'tasks': [{'status': 'Done'}, {'status': 'Doing', 'summary': 'Download Chromium',
                                                            'progress': {'done': 10, 'total': 20}}]},
            {'ready': True, 'status': 'Done'},
        ]
        reqs = manager.get_upgrade_requirements(models[:1], None, Mock())
        watcher = Mock()
        with patch('dylathleen.gems.snap.controller.snap.start_refresh') as start, \
                patch('dylathleen.gems.snap.controller.ProcessHandler') as handler, \
                patch('dylathleen.gems.snap.controller.time.sleep'):
            handler.return_value.handle_simple.return_value = (True, '72\n')
            self.assertTrue(manager.upgrade(reqs, 'test', watcher))
        start.assert_called_once_with(('chromium',), 'test', None)
        self.assertEqual([call.args[0] for call in watcher.change_progress.call_args_list], [0, 75, 100])
        watcher.change_substatus.assert_called_with('Download Chromium')
        self.assertEqual(self.snapd.change.call_count, 2)

        self.chromium.update(revision='3610', version='158.0.8127.88')
        self.snapd.available_updates.return_value = None
        browser, runtime = manager.read_installed_after_transaction(None, internet_available=True).installed
        self.assertEqual((browser.rev, browser.tracking, browser.update), ('3610', 'latest/stable', False))
        self.assertEqual((runtime.rev, runtime.target_revision, runtime.update), ('180', '184', True))
        self.snapd.available_updates.assert_called_once_with()
        self.assertEqual([row.name for row in manager.list_updates(True)], [runtime.name])

    def test_refresh_reports_daemon_failure_and_lost_status(self):
        manager = self.manager()
        for replies, message in (([{'ready': True, 'status': 'Error', 'err': 'store failed'}], 'store failed'),
                                 ([None, None], 'Could not confirm the result of Snap change 72. See snap tasks.')):
            with self.subTest(replies=replies):
                self.snapd.change.side_effect = replies
                watcher = Mock()
                with patch('dylathleen.gems.snap.controller.snap.start_refresh'), \
                        patch('dylathleen.gems.snap.controller.ProcessHandler') as handler, \
                        patch('dylathleen.gems.snap.controller.time.sleep'), \
                        patch('dylathleen.gems.snap.controller.DAEMON_RESTART_GRACE', 0):
                    handler.return_value.handle_simple.return_value = (True, '72\n')
                    self.assertFalse(manager._refresh(('chromium',), None, watcher))
                watcher.print.assert_called_with(message)
                watcher.change_progress.assert_called_once_with(0)

    def test_refresh_reconnects_after_temporary_snapd_restart(self):
        manager = self.manager()
        self.snapd.change.side_effect = [None] * 4 + [{'ready': True, 'status': 'Done'}]
        watcher = Mock()
        with patch('dylathleen.gems.snap.controller.snap.start_refresh'), \
                patch('dylathleen.gems.snap.controller.ProcessHandler') as handler, \
                patch('dylathleen.gems.snap.controller.time.sleep'):
            handler.return_value.handle_simple.return_value = (True, '72\n')
            self.assertTrue(manager._refresh(('snapd',), None, watcher))
        watcher.change_progress.assert_called_with(100)

    def test_change_channel_distinguishes_store_failure_empty_and_cancellation(self):
        manager = self.manager()
        pkg = manager._map_to_app(self.chromium, installed=True)
        watcher = Mock()
        self.snapd.find_by_name.return_value = None
        self.assertFalse(manager.change_channel(pkg, None, watcher))
        self.assertEqual(watcher.show_message.call_args.kwargs['type_'], MessageType.WARNING)
        self.assertIn('chromium from the Snap Store', watcher.show_message.call_args.kwargs['body'])
        self.snapd.find_by_name.return_value = [{'name': 'chromium', 'channels': {'latest/stable': {}}}]
        self.assertFalse(manager.change_channel(pkg, None, watcher))
        self.assertEqual(watcher.show_message.call_args.kwargs['body'], 'No alternative channel is available for chromium.')
        watcher.reset_mock()
        self.snapd.find_by_name.return_value[0]['channels']['latest/beta'] = {}
        watcher.request_confirmation.return_value = False
        self.assertFalse(manager.change_channel(pkg, None, watcher))
        watcher.show_message.assert_not_called()
        watcher.request_confirmation.return_value = True
        with patch.object(manager, '_refresh', return_value=True) as refresh:
            self.assertTrue(manager.change_channel(pkg, 'test', watcher))
            refresh.assert_called_once_with(('chromium',), 'test', watcher, 'latest/beta')

    def test_refresh_runs_only_explicitly_named_snaps_without_changing_channels(self):
        with patch('dylathleen.gems.snap.snap.SimpleProcess') as process:
            start_refresh(('chromium', 'core22'), 'test')
            process.assert_called_once_with(['snap', 'refresh', '--no-wait', '--', 'chromium', 'core22'],
                                            root_password='test', lang=None)
