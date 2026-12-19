import io
import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from dylathleen.api.abstract.controller import InventoryState
from dylathleen.api.abstract.view import MessageType
from dylathleen.api.exception import OperationOutcomeUnknown
from dylathleen.api.progress import Outcome, Phase
from dylathleen.cli.controller import CLIManager
from dylathleen.commons.view_utils import get_human_size_str
from dylathleen.daemon.client import UpgradeCancelled
from dylathleen.gems.snap import ROOT_DIR
from dylathleen.gems.snap.controller import SnapManager
from dylathleen.gems.snap.snap import start_refresh
from dylathleen.gems.snap.snapd import ChangeNotFound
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
        self.snapd.active_changes.return_value = []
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

    def test_installed_info_reports_installed_size_even_with_an_update(self):
        manager = self.manager()
        self.chromium.update({'installed-size': 2048, 'download-size': 1024})
        packages = manager.read_installed(None, internet_available=True).installed
        info = manager.get_info(next(pkg for pkg in packages if pkg.name == 'chromium'))
        self.assertEqual(get_human_size_str(2048), info['installed_size'])
        self.assertNotIn('download_size', info)

    def test_available_info_reports_only_download_size(self):
        manager = self.manager()
        record = {**self.chromium, 'installed-size': 2048, 'download-size': 1024}
        info = manager.get_info(manager._map_to_app(record, installed=False))
        self.assertEqual(get_human_size_str(1024), info['download_size'])
        self.assertNotIn('installed_size', info)

    def test_local_snap_does_not_hide_a_store_update_or_a_failed_store_request(self):
        manager = self.manager()
        local = dict(name='local', id='', revision='x1', version='1', status='active')
        self.snapd.list_all_snaps.return_value = [local]
        self.assertEqual([], manager.list_updates(True))
        self.snapd.available_updates.assert_not_called()
        self.assertFalse(manager.update_check_status().incomplete)
        self.assertEqual('unsupported', manager.update_check_status().issues[0]['status'])
        self.snapd.list_all_snaps.return_value.append(self.chromium)
        self.assertEqual(['chromium'], [u.name for u in manager.list_updates(True)])
        self.assertEqual(InventoryState.CHECKED, manager.read_installed(None, internet_available=True).inventory_state)
        manager.update_cache.path.unlink()
        self.snapd.available_updates.return_value = None
        self.assertEqual([], manager.list_updates(True))
        self.assertTrue(manager.update_check_status().incomplete)
        self.assertEqual(['unsupported', 'error'], [i['status'] for i in manager.update_check_status().issues])

    def test_failed_check_is_distinct_from_an_empty_update_list(self):
        manager = GenericSoftwareManager([self.manager()], self.context, self.config)
        for response, expected in ((None, InventoryState.UNCHECKED), ([], InventoryState.CHECKED)):
            self.snapd.available_updates.return_value = response
            result = manager.read_installed()
            self.assertFalse(any(pkg.update for pkg in result.installed))
            self.assertEqual({type(result.installed[0]): expected}, result.inventory_states)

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
        watcher = Mock(should_stop=lambda: False)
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
            watcher = Mock(should_stop=lambda: False)
            self.assertTrue(manager.upgrade(requirements, None, watcher))
            refresh.assert_called_once_with((runtime.name,), None, watcher)
        other_reader.revert_ignored_update(other_browser)
        self.assertEqual(len(manager.list_updates(True)), 2)

    def test_refresh_tracks_snapd_completion_before_reloading_local_inventory(self):
        manager = self.manager()
        models = manager.read_installed(None, internet_available=True).installed
        self.snapd.change.side_effect = [
            {'ready': False, 'tasks': [{'status': 'Done'}, {'status': 'Doing', 'summary': 'Download Chromium',
                                                            'kind': 'download-snap', 'id': '4',
                                                            'progress': {'done': 10, 'total': 20}}]},
            {'ready': True, 'status': 'Done'},
        ]
        rows = [self.chromium.copy(), self.gnome.copy()]
        self.snapd.list_all_snaps.return_value = [{**rows[0], 'revision': '3610'}, rows[1]]
        reqs = manager.get_upgrade_requirements(models[:1], None, Mock())
        watcher = Mock(should_stop=lambda: False)
        with patch('dylathleen.gems.snap.controller.snap.start_refresh') as start, \
                patch('dylathleen.gems.snap.controller.ProcessHandler') as handler, \
                patch('dylathleen.gems.snap.controller.time.sleep'):
            handler.return_value.handle_simple.return_value = (True, '72\n')
            self.assertTrue(manager.upgrade(reqs, 'test', watcher))
        start.assert_called_once_with(('chromium',), 'test', None)
        measured = [call.args[0] for call in watcher.report_progress.call_args_list
                    if call.args[0].phase is Phase.DOWNLOADING]
        self.assertEqual([.5], [item.fraction for item in measured])
        self.assertEqual('Download Chromium', measured[0].detail)
        self.assertEqual((10, 20), (measured[0].bytes_done, measured[0].bytes_total))
        watcher.finish_items.assert_any_call((models[0],), Outcome.SUCCESS)
        watcher.change_progress.assert_not_called()
        self.assertEqual(self.snapd.change.call_count, 2)

        self.chromium.update(revision='3610', version='158.0.8127.88')
        self.snapd.available_updates.return_value = None
        browser, runtime = manager.read_installed_after_transaction(None, internet_available=True).installed
        self.assertEqual((browser.rev, browser.tracking, browser.update), ('3610', 'latest/stable', False))
        self.assertEqual((runtime.rev, runtime.target_revision, runtime.update), ('180', '184', True))
        self.snapd.available_updates.assert_called_once_with()
        self.assertEqual([row.name for row in manager.list_updates(True)], [runtime.name])

    def _submit_fixture(self):
        started = self.enterContext(patch('dylathleen.gems.snap.controller.snap.start_refresh'))
        handler = self.enterContext(patch('dylathleen.gems.snap.controller.ProcessHandler'))
        handler.return_value.handle_simple.return_value = (True, '72\n')
        self.enterContext(patch('dylathleen.gems.snap.controller.time.sleep'))
        return started, handler.return_value.handle_simple

    def enterContext(self, context):
        result = context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)
        return result

    def test_refresh_reports_a_daemon_error(self):
        manager = self.manager()
        start, _ = self._submit_fixture()
        self.snapd.change.return_value = {'ready': True, 'status': 'Error', 'err': 'store failed'}
        watcher = Mock(should_stop=lambda: False)
        self.assertFalse(manager._refresh(('chromium',), None, watcher))
        watcher.print.assert_called_with('store failed')
        start.assert_called_once()

    def test_missing_change_reports_an_unknown_result_and_does_not_retry_submission(self):
        manager = self.manager()
        start, _ = self._submit_fixture()
        self.snapd.change.side_effect = ChangeNotFound()
        watcher = Mock(should_stop=lambda: False)
        with self.assertRaises(OperationOutcomeUnknown):
            manager._refresh(('chromium',), None, watcher)
        start.assert_called_once()
        watcher.print.assert_called_once_with('The result of Snap change 72 is unknown. See snap tasks.')

    def test_refresh_observes_past_the_previous_deadline_including_a_waiting_change(self):
        manager = self.manager()
        start, _ = self._submit_fixture()
        now = 0

        def observe(_):
            nonlocal now
            now += 1801
            if now < 3602:
                return {'ready': False, 'status': 'Doing'}
            if now < 5403:
                return {'ready': False, 'status': 'Wait'}
            return {'ready': True, 'status': 'Done'}

        self.snapd.change.side_effect = observe
        watcher = Mock(should_stop=lambda: False)
        with patch('dylathleen.gems.snap.controller.time.monotonic', side_effect=lambda: now):
            self.assertTrue(manager._refresh(('chromium',), None, watcher))
        watcher.print.assert_any_call('Snap change 72 is waiting for a system action. See snap tasks.')
        self.assertEqual(Phase.FINALIZING, watcher.report_progress.call_args.args[0].phase)
        self.assertIsNone(watcher.report_progress.call_args.args[0].fraction)
        self.assertEqual(self.snapd.change.call_count, 3)
        start.assert_called_once()

    def test_refresh_reconnects_to_the_same_change_after_prolonged_loss(self):
        manager = self.manager()
        start, _ = self._submit_fixture()
        self.snapd.change.side_effect = [None] * 12 + [{'ready': True, 'status': 'Done'}]
        watcher = Mock(should_stop=lambda: False)
        self.assertTrue(manager._refresh(('snapd',), None, watcher))
        self.assertEqual([('72',)] * 13, [entry.args for entry in self.snapd.change.call_args_list])
        watcher.print.assert_any_call('Observing Snap change 72.')
        self.assertEqual(Phase.FINALIZING, watcher.report_progress.call_args.args[0].phase)
        self.assertIsNone(watcher.report_progress.call_args.args[0].fraction)
        start.assert_called_once()

    def test_monitoring_is_logged_once_per_task_and_meaningful_transitions_are_kept(self):
        manager = self.manager()
        start, _ = self._submit_fixture()
        monitoring = {'kind': 'check-rerefresh', 'id': '5', 'summary': 'Monitoring snap', 'status': 'Doing'}
        next_monitor = {**monitoring, 'id': '6'}
        download = {'kind': 'download-snap', 'id': '1', 'summary': 'Download Chromium', 'status': 'Doing'}
        self.snapd.change.side_effect = [
            {'tasks': [monitoring]},
            {'tasks': [monitoring, download]},
            {'tasks': [monitoring]},
            None,
            {'status': 'Wait', 'tasks': [monitoring]},
            {'tasks': [monitoring, download]},
            {'tasks': [next_monitor]},
            {'status': 'Done', 'ready': True},
        ]
        watcher = Mock(should_stop=lambda: False)
        self.assertTrue(manager._refresh(('chromium',), None, watcher))
        self.assertEqual([
            'Monitoring snap', 'Download Chromium',
            'The status of Snap change 72 is temporarily unknown. Reconnecting to snapd…',
            'Observing Snap change 72.', 'Snap change 72 is waiting for a system action. See snap tasks.',
            'Download Chromium', 'Monitoring snap', 'Snap update completed for chromium.',
        ], [call.args[0] for call in watcher.print.call_args_list])
        start.assert_called_once()

    def test_cancel_observation_persists_id_for_resume_without_resubmitting(self):
        manager = self.manager()
        start, _ = self._submit_fixture()
        stopped = False

        def observe(_):
            nonlocal stopped
            stopped = True
            return {'ready': False, 'status': 'Doing'}

        self.snapd.change.side_effect = observe
        watcher = Mock(should_stop=lambda: stopped)
        with self.assertRaises(UpgradeCancelled):
            manager._refresh(('chromium',), None, watcher)
        watcher.print.assert_called_once_with('Stopped observing Snap change 72. snapd may still be running it.')
        new_manager = self.manager()
        self.assertEqual(['clean_unused', 'observe_refreshes'],
                         [action.manager_method for action in new_manager.gen_custom_actions()])

        self.snapd.change.side_effect = None
        self.snapd.change.return_value = {'ready': True, 'status': 'Done'}
        self.assertTrue(new_manager.observe_refreshes(None, Mock(should_stop=lambda: False)))
        self.assertEqual(['clean_unused'], [action.manager_method for action in manager.gen_custom_actions()])
        self.assertEqual([('72',), ('72',)], [entry.args for entry in self.snapd.change.call_args_list])
        start.assert_called_once()

    def test_snapd_cancellation_is_distinct_from_error(self):
        manager = self.manager()
        self._submit_fixture()
        self.snapd.change.return_value = {'ready': True, 'status': 'Undone'}
        watcher = Mock(should_stop=lambda: False)
        with self.assertRaises(UpgradeCancelled):
            manager._refresh(('chromium',), None, watcher)
        watcher.print.assert_called_once_with('Snap change 72 was cancelled in snapd.')
        self.assertEqual(['clean_unused'], [action.manager_method for action in manager.gen_custom_actions()])

    def test_overlapping_saved_change_is_observed_without_claiming_the_new_selection_completed(self):
        manager = self.manager()
        start, _ = self._submit_fixture()
        stopped = False

        def detach(_):
            nonlocal stopped
            stopped = True
            return {'ready': False, 'status': 'Doing'}

        self.snapd.change.side_effect = detach
        with self.assertRaises(UpgradeCancelled):
            manager._refresh(('chromium',), None, Mock(should_stop=lambda: stopped))
        self.snapd.change.side_effect = None
        self.snapd.change.return_value = {'ready': True, 'status': 'Done'}
        watcher = Mock(should_stop=lambda: False)
        with self.assertRaises(OperationOutcomeUnknown):
            self.manager()._refresh(('chromium', 'snapd'), None, watcher)
        watcher.print.assert_any_call('Snap update completed for chromium.')
        watcher.print.assert_called_with('Observed the previous Snap change 72. The new selection was not submitted.')
        start.assert_called_once()

    def test_preflight_does_not_submit_overlapping_packages_or_submit_when_unreachable(self):
        manager = self.manager()
        start, _ = self._submit_fixture()
        for active in ([{'id': '10'}], None):
            with self.subTest(active=active):
                self.snapd.active_changes.side_effect = [[], active]
                with self.assertRaises(OperationOutcomeUnknown):
                    manager._refresh(('snapd', 'chromium'), None, Mock(should_stop=lambda: False))
        start.assert_not_called()
        self.snapd.change.assert_not_called()

    def test_submission_timeout_is_unknown_and_later_click_does_not_duplicate_active_change(self):
        manager = self.manager()
        start, run = self._submit_fixture()
        run.side_effect = subprocess.TimeoutExpired('snap refresh', 45)
        watcher = Mock(should_stop=lambda: False)
        with self.assertRaises(OperationOutcomeUnknown):
            manager._refresh(('chromium',), None, watcher)
        self.snapd.active_changes.return_value = [{'id': '7'}]
        with self.assertRaises(OperationOutcomeUnknown):
            manager._refresh(('chromium',), None, watcher)
        start.assert_called_once()

    def test_install_remove_and_revert_observe_native_changes(self):
        manager = self.manager()
        model = manager._map_to_app(self.chromium, installed=True)
        for verb, execution in (
            ('install', lambda watcher: manager.install(model, 'password', None, watcher).success),
            ('remove', lambda watcher: manager.uninstall(model, 'password', watcher, None).success),
            ('revert', lambda watcher: manager.downgrade(model, 'password', watcher)),
        ):
            with self.subTest(verb=verb), patch('dylathleen.gems.snap.snap.SimpleProcess') as proc, \
                    patch('dylathleen.gems.snap.controller.ProcessHandler') as handler, \
                    patch.object(manager, '_request_channel_installation', return_value='latest/edge'), \
                    patch('dylathleen.gems.snap.controller.time.sleep'):
                handler.return_value.handle_simple.return_value = (True, '72\n')
                self.snapd.change.reset_mock()
                self.snapd.change.side_effect = [
                    {'ready': False, 'tasks': [{'status': 'Doing', 'summary': 'Running hook',
                                                'progress': {'done': 0, 'total': 1}}]},
                    {'ready': True, 'status': 'Done'},
                ]
                watcher = Mock(should_stop=lambda: False)
                self.assertTrue(execution(watcher))
                args = proc.call_args.args[0] if proc.call_args.args else proc.call_args.kwargs['cmd']
                self.assertEqual(('snap', verb, '--no-wait'), tuple(args[:3]))
                self.assertEqual('chromium', args[-1])
                self.assertEqual('password', proc.call_args.kwargs['root_password'])
                if verb == 'install':
                    self.assertIn('--channel=latest/edge', args)
                self.assertEqual(2, self.snapd.change.call_count)
                phases = [call.args[0] for call in watcher.report_progress.call_args_list]
                self.assertTrue(all(phase.fraction is None for phase in phases))
                self.assertEqual(['clean_unused'], [action.manager_method for action in manager.gen_custom_actions()])

    def test_partial_group_success_is_verified_by_revision(self):
        manager = self.manager()
        models = manager.read_installed(None, internet_available=True).installed
        self.snapd.list_all_snaps.return_value = [self.chromium, {**self.gnome, 'revision': '184'}]
        self._submit_fixture()
        self.snapd.change.return_value = {'ready': True, 'status': 'Error', 'err': 'store failed'}
        watcher = Mock(should_stop=lambda: False)
        reqs = manager.get_upgrade_requirements(models, None, watcher)
        self.assertFalse(manager.upgrade(reqs, 'test', watcher))
        browser, runtime = models
        watcher.finish_items.assert_any_call((browser,), Outcome.UNKNOWN)
        watcher.finish_items.assert_any_call((runtime,), Outcome.SUCCESS)

    def test_change_channel_distinguishes_store_failure_empty_and_cancellation(self):
        manager = self.manager()
        pkg = manager._map_to_app(self.chromium, installed=True)
        watcher = Mock(should_stop=lambda: False)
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
