import io
import json
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from unittest import TestCase
from unittest.mock import Mock, patch

from dylathleen.api.abstract.controller import UpdateCheckStatus
from dylathleen.api.abstract.model import PackageUpdate
from dylathleen.cli.controller import CLIManager
from dylathleen.view.qt.systray import TrayIcon, UpdateCheck, list_updates


class UpdateStatusTest(TestCase):
    def test_cli_preserves_json_list_and_exposes_explicit_incomplete_status(self):
        manager = Mock()
        manager.list_updates.return_value = []
        manager.update_check_status.return_value = UpdateCheckStatus(incomplete=True, review_required=True)
        cli = CLIManager(manager)
        for with_status, expected in ((False, []), (True, {'updates': [], 'incomplete': True,
                                                         'review_required': True})):
            output = io.StringIO()
            with redirect_stdout(output):
                cli.list_updates('json', with_status)
            self.assertEqual(expected, json.loads(output.getvalue()))
        with redirect_stdout(io.StringIO()) as output:
            cli.list_updates('text')
        self.assertIn('AppImage source or build variant needs review', output.getvalue())

    def test_tray_only_reads_stdout_even_with_binary_stderr_and_spaces_in_path(self):
        record = PackageUpdate('demo', '2', 'Flatpak', 'Editor')
        with TemporaryDirectory() as root:
            cli = Path(root) / 'test cli'
            for incomplete in (False, True):
                payload = json.dumps(dict(updates=[record.as_dict()], incomplete=incomplete))
                cli.write_text(f"#!/bin/sh\nprintf 'warning\\377' >&2\necho '{payload}'\n")
                cli.chmod(0o700)
                with patch('dylathleen.view.qt.systray.get_cli_path', return_value=str(cli)):
                    self.assertEqual(([record], incomplete, False), list_updates(Mock()))

    def test_tray_rejects_failed_cli_and_invalid_reports(self):
        valid = '{"updates": [], "incomplete": false}'
        invalid = ['', 'warning\n' + valid, '[]', '{}', '{"updates": {}, "incomplete": false}',
                   '{"updates": [], "incomplete": "false"}', '{"updates": [], "incomplete": false, "review_required": 1}',
                   '{"updates": [{"type": null, "id": "a", "name": "b", "version": "1"}], "incomplete": false}']
        with patch('dylathleen.view.qt.systray.get_cli_path', return_value='/tmp/cli'), \
                patch('dylathleen.view.qt.systray.run') as run:
            for code, output in [(1, valid)] + [(0, value) for value in invalid]:
                with self.subTest(output=output):
                    run.return_value = Mock(returncode=code, stdout=output)
                    self.assertIsNone(list_updates(Mock()))

    def test_worker_distinguishes_failure_from_partial_report(self):
        worker = Mock()
        worker.isInterruptionRequested.side_effect = [False, False, False, True]
        with patch('dylathleen.view.qt.systray.current_minutes', return_value=60), \
                patch('dylathleen.view.qt.systray.os.remove'), \
                patch('dylathleen.view.qt.systray.list_updates', side_effect=[None, OSError(), ([], True, False)]):
            UpdateCheck.run(worker)
        self.assertEqual(2, worker.failed.emit.call_count)
        worker.signal.emit.assert_called_once_with([], True, False)

    def test_tray_failure_preserves_icon_and_deduplicates_until_valid_result(self):
        tray = Mock(lock_notify=Lock(), last_updates={'Snap:demo:2'}, check_failed=False, check_incomplete=False,
                    check_review_required=False, update_notification=True,
                    i18n={'tray.action.manage': 'Manage', 'tray.warning.failed': 'Check failed',
                          'tray.warning.incomplete': 'Incomplete'})
        with patch('dylathleen.view.qt.systray.util.notify_user') as notify:
            TrayIcon.notify_failure(tray)
            TrayIcon.notify_failure(tray)
            notify.assert_called_once_with(msg='Manage (Dylath-Leen)\nCheck failed')
            tray.setIcon.assert_not_called()
            self.assertEqual({'Snap:demo:2'}, tray.last_updates)
            TrayIcon.notify_updates(tray, [], True)
            notify.assert_called_with(msg='Manage (Dylath-Leen)\nIncomplete')
            TrayIcon.notify_updates(tray, [])
            self.assertFalse(tray.last_updates)
            TrayIcon.notify_failure(tray)
            self.assertEqual(3, notify.call_count)

    def test_tray_snapshot_requires_a_recent_successful_service_report(self):
        from dylathleen.cli.controller import system_snapshot
        data = {'debget': {'demo': ['1', 'installed', 'apt']}, 'checked': 100}
        with (patch('dylathleen.cli.controller.load', return_value=data),
              patch('dylathleen.cli.controller.time.time', return_value=200),
              patch('dylathleen.cli.controller.version_cache_seconds', return_value=300)):
            self.assertEqual({'bin'}, set(system_snapshot()['errors']))
            data['checked'] = -200
            self.assertEqual(['debget:demo'], system_snapshot()['stale'])
            data.update(bins={'/bin/tool': {'pinned': True}}, unsupported=['debget:demo'])
            self.assertEqual([], system_snapshot()['stale'])
            self.assertEqual({}, system_snapshot()['errors'])
            self.assertNotIn('errors', data)

    def test_cli_and_tray_keep_other_updates_on_backend_failure(self):
        from dylathleen.view.core.controller import GenericSoftwareManager
        from dylathleen.view.core.config import CoreConfigManager
        from dylathleen.gems.snap.model import SnapApplication
        from dylathleen.gems.flatpak.model import FlatpakApplication
        failed, working = Mock(), Mock()
        for backend, model in ((failed, SnapApplication), (working, FlatpakApplication)):
            backend.get_managed_types.return_value = {model}
            backend.can_work.return_value = (True, None)
        failed.list_updates.side_effect = OSError('unavailable')
        working.list_updates.return_value = [PackageUpdate('example', '2', 'Flatpak', 'Editor')]
        working.update_check_status.return_value = UpdateCheckStatus()
        manager = GenericSoftwareManager([failed, working], Mock(), CoreConfigManager().get_default_config())
        with redirect_stdout(io.StringIO()) as output:
            CLIManager(manager).list_updates('json', True)
        with (patch('dylathleen.view.qt.systray.get_cli_path', return_value='/tmp/dylathleen-cli'),
              patch('dylathleen.view.qt.systray.run', return_value=Mock(returncode=0, stdout=output.getvalue()))):
            updates, incomplete, review = list_updates(Mock())
        self.assertTrue(incomplete)
        self.assertFalse(review)
        self.assertEqual(['Editor'], [u.name for u in updates])
        tray = Mock(lock_notify=Lock(), last_updates=set(), check_incomplete=False,
                    check_review_required=False, update_notification=False,
                    i18n={'notification.update': '{} update', 'tray.warning.incomplete': 'Incomplete'})
        TrayIcon.notify_updates(tray, updates, incomplete, review)
        tray.setToolTip.assert_called_once_with('1 update\nIncomplete')

    def test_tray_receives_incomplete_check_without_mistaking_it_for_no_updates(self):
        with patch('dylathleen.view.qt.systray.get_cli_path', return_value='/path with spaces/dylathleen-cli'), \
                patch('dylathleen.view.qt.systray.run',
                      return_value=Mock(returncode=0, stdout='{"updates": [], "incomplete": true, "review_required": true}')) as execute:
            self.assertEqual(([], True, True), list_updates(Mock()))
        execute.assert_called_once_with(['/path with spaces/dylathleen-cli', 'updates', '-f', 'json',
                                         '--with-status', '--system-snapshot'], capture_output=True)

    def test_tray_recognizes_new_snap_revision_with_same_version(self):
        tray = Mock(lock_notify=Lock(), last_updates={'Snap:runtime:1:gnome:180'}, check_incomplete=False,
                    check_review_required=False, update_notification=True, i18n={'notification.update': '{} update'})
        result = {'updates': [PackageUpdate('runtime', '1', 'Snap', 'gnome', revision='184').as_dict()],
                  'incomplete': False, 'review_required': False}
        with patch('dylathleen.view.qt.systray.get_cli_path', return_value='/usr/bin/dylathleen-cli'), \
                patch('dylathleen.view.qt.systray.run', return_value=Mock(returncode=0, stdout=json.dumps(result))):
            state = list_updates(Mock())
        with patch('dylathleen.view.qt.systray.util.notify_user') as notify:
            TrayIcon.notify_updates(tray, *state)
            TrayIcon.notify_updates(tray, *state)
        notify.assert_called_once_with(msg='1 update')
        self.assertEqual({'Snap:runtime:1:gnome:184'}, tray.last_updates)

    def test_tray_notifies_once_when_incomplete_check_becomes_actionable(self):
        tray = Mock(lock_notify=Lock(), last_updates={'AppImage:demo:2'}, check_incomplete=True,
                    check_review_required=False, update_notification=True,
                    i18n={'tray.action.manage': 'Manage', 'tray.warning.incomplete': 'Incomplete',
                          'tray.warning.appimage_review': 'Review AppImage'})

        with patch('dylathleen.view.qt.systray.util.notify_user') as notify:
            TrayIcon.notify_updates(tray, [], True, True)
            TrayIcon.notify_updates(tray, [], True, True)

        notify.assert_called_once_with(msg='Manage (Dylath-Leen)\nIncomplete\nReview AppImage')
        self.assertEqual({'AppImage:demo:2'}, tray.last_updates)
        tray.show_manage_window.assert_not_called()

    def test_gui_warnings_do_not_request_releases(self):
        from dylathleen.view.core.controller import GenericSoftwareManager

        manager = Mock(managers=[])
        manager.context.is_internet_available.return_value = True
        self.assertEqual([], GenericSoftwareManager.list_warnings(manager))
        manager.http_client.get_json.assert_not_called()
        manager.context.http_client.get_json.assert_not_called()

    def test_registered_debget_update_for_dylathleen_is_an_ordinary_package(self):
        update = PackageUpdate('dylathleen', '1.1.1', 'debget', 'Dylath-Leen')
        tray = Mock(lock_notify=Lock(), last_updates=set(), check_incomplete=False,
                    check_review_required=False, update_notification=True, i18n={'notification.update': '{} update'})
        with patch('dylathleen.view.qt.systray.util.notify_user') as notify:
            TrayIcon.notify_updates(tray, [update])
            notify.assert_called_once_with(msg='1 update')
        self.assertEqual({'debget:dylathleen:1.1.1'}, tray.last_updates)
