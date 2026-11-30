import io
import json
from contextlib import redirect_stdout
from unittest import TestCase
from unittest.mock import Mock, patch

from dylathleen.cli.controller import CLIManager
from dylathleen.view.qt.systray import list_updates


class UpdateStatusTest(TestCase):
    def test_cli_preserves_json_list_and_exposes_explicit_incomplete_status(self):
        manager = Mock()
        manager.list_updates.return_value = []
        manager.updates_incomplete.return_value = True
        cli = CLIManager(manager)
        for with_status, expected in ((False, []), (True, {'updates': [], 'incomplete': True})):
            output = io.StringIO()
            with redirect_stdout(output):
                cli.list_updates('json', with_status)
            self.assertEqual(expected, json.loads(output.getvalue()))
        with redirect_stdout(io.StringIO()) as output:
            cli.list_updates('text')
        self.assertIn('AppImage update check incomplete', output.getvalue())

    def test_tray_receives_incomplete_check_without_mistaking_it_for_no_updates(self):
        with patch('dylathleen.view.qt.systray.get_cli_path', return_value='/path with spaces/dylathleen-cli'), \
                patch('dylathleen.view.qt.systray.system.execute',
                      return_value=(0, '{"updates": [], "incomplete": true}')) as execute:
            self.assertEqual(([], True), list_updates(Mock()))
        execute.assert_called_once_with("'/path with spaces/dylathleen-cli' updates -f json --with-status")
