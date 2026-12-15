import io
import json
from contextlib import redirect_stdout
from threading import Lock
from unittest import TestCase
from unittest.mock import Mock, patch

from dylathleen.api.abstract.controller import UpdateCheckStatus
from dylathleen.api.abstract.model import PackageUpdate
from dylathleen.cli.controller import CLIManager
from dylathleen.view.qt.systray import TrayIcon, list_updates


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

    def test_tray_receives_incomplete_check_without_mistaking_it_for_no_updates(self):
        with patch('dylathleen.view.qt.systray.get_cli_path', return_value='/path with spaces/dylathleen-cli'), \
                patch('dylathleen.view.qt.systray.system.execute',
                      return_value=(0, '{"updates": [], "incomplete": true, "review_required": true}')) as execute:
            self.assertEqual(([], True, True), list_updates(Mock()))
        execute.assert_called_once_with("'/path with spaces/dylathleen-cli' updates -f json --with-status --system-snapshot")

    def test_tray_recognizes_new_snap_revision_with_same_version(self):
        tray = Mock(lock_notify=Lock(), last_updates={'Snap:runtime:1:gnome:180'}, check_incomplete=False,
                    check_review_required=False, update_notification=True, i18n={'notification.update': '{} update'})
        result = {'updates': [PackageUpdate('runtime', '1', 'Snap', 'gnome', revision='184').as_dict()],
                  'incomplete': False, 'review_required': False}
        with patch('dylathleen.view.qt.systray.get_cli_path', return_value='/usr/bin/dylathleen-cli'), \
                patch('dylathleen.view.qt.systray.system.execute', return_value=(0, json.dumps(result))):
            state = list_updates(Mock())
        with patch('dylathleen.view.qt.systray.util.notify_user') as notify:
            TrayIcon.notify_updates(tray, *state)
            TrayIcon.notify_updates(tray, *state)
        notify.assert_called_once_with(msg='1 update')
        self.assertEqual({'Snap:runtime:1:gnome:184'}, tray.last_updates)

    def test_tray_notifies_once_when_incomplete_check_becomes_actionable(self):
        tray = Mock(lock_notify=Lock(), last_updates={'AppImage:demo:2'}, check_incomplete=True,
                    check_review_required=False, update_notification=True,
                    i18n={'tray.action.manage': 'Manage', 'tray.warning.appimage_review': 'Review AppImage'})

        with patch('dylathleen.view.qt.systray.util.notify_user') as notify:
            TrayIcon.notify_updates(tray, [], True, True)
            TrayIcon.notify_updates(tray, [], True, True)

        notify.assert_called_once_with(msg='Manage (Dylath-Leen)\nReview AppImage')
        self.assertEqual({'AppImage:demo:2'}, tray.last_updates)
        tray.show_manage_window.assert_not_called()

    def test_tray_announces_final_release_after_rc_but_not_older_stable(self):
        from tempfile import TemporaryDirectory
        from dylathleen.view.core import update
        client = Mock()
        with TemporaryDirectory() as cache, patch.object(update, 'CACHE_DIR', cache), \
                patch.object(update, '__version__', '0.8.0rc1'):
            for tag, expected in [('v0.7.4', None), ('v0.8.0', 'v0.8.0'), ('v0.8.0', None)]:
                client.get_json.return_value = [dict(draft=False, tag_name=tag)]
                self.assertEqual(expected, update.check_for_update(
                    Mock(), client, {'tray.warning.update_available': '{1}'}, tray=True))
