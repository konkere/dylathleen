from unittest import TestCase
from unittest.mock import Mock, patch

from dylathleen.api.progress import Phase
from dylathleen.commons.system import SimpleProcess
from dylathleen.gems.flatpak import transaction


class FlatpakTransactionTest(TestCase):
    def test_cli_discards_full_terminal_frames_and_keeps_diagnostics_including_percent(self):
        watcher = Mock()
        command = SimpleProcess(('/usr/bin/python3', '-c',
                                 'import os; os.write(1, "Working…\\nWorking…               0%  4.1 MB/s\\n'
                                 'Working ███    40%\\rWorking ████   74%\\nWarning: 14% free\\n".encode())'))
        ok, output = transaction.run_cli(command, watcher)
        self.assertTrue(ok)
        self.assertIn('74%', output)
        self.assertIn('Warning: 14% free', [call.args[0] for call in watcher.print.call_args_list])
        self.assertNotIn('Working ████   74%', [call.args[0] for call in watcher.print.call_args_list])
        steps = [call.args[0] for call in watcher.report_progress.call_args_list]
        self.assertEqual([None, 0, 40, 74], [step.percent for step in steps])
        self.assertTrue(all(step.phase is Phase.APPLYING for step in steps))
        self.assertEqual(4_100_000, steps[1].bytes_per_second)

    def test_system_and_ambiguous_names_stay_with_existing_cli_authentication(self):
        watcher = Mock()
        with patch.dict('os.environ', {'SSH_CONNECTION': 'fixture', 'DISPLAY': 'localhost:10.0'}):
            self.assertIsNone(transaction.run_user('system', 'install', ('app/org.example.Fixture/x86_64/stable',),
                                                   watcher, origin='test'))
        self.assertIsNone(transaction.run_user('user', 'install', ('org.example.Fixture',), watcher, origin='test'))
        watcher.should_stop.assert_not_called()
