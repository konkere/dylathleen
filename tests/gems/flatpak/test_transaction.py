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
            for scope in ('user', 'system'):
                self.assertIsNone(transaction.run_user(scope, 'install', ('app/org.example.Fixture/x86_64/stable',),
                                                       watcher, origin='test'))
        self.assertIsNone(transaction.run_user('user', 'install', ('org.example.Fixture',), watcher, origin='test'))
        watcher.should_stop.assert_not_called()

    def test_global_update_matches_partial_runtime_and_verifies_full_commits(self):
        from dylathleen.api.progress import Outcome, package_key
        from dylathleen.gems.flatpak.controller import FlatpakManager
        from dylathleen.gems.flatpak.model import FlatpakApplication
        from dylathleen.view.qt.package_actions import upgrade_build
        from dylathleen.view.qt.thread import CustomAction

        manager = FlatpakManager(Mock())
        manager.i18n = {'flatpak.progress.unchanged': '{}', 'flatpak.progress.unverified': '{}'}
        ref = Mock()
        ref.format_ref.return_value = 'runtime/org.example.Locale/x86_64/stable'
        ref.get_name.return_value = 'org.example.Locale'
        ref.get_origin.return_value = 'fixture'
        ref.get_subpaths.return_value = ['/en']
        ref.get_commit.return_value = 'a' * 64
        ref.get_latest_commit.return_value = 'a' * 64
        queued = manager._queued_update('user', ref)
        actual = FlatpakApplication(id='org.example.Locale', installation='user', origin='fixture',
                                    runtime=True, partial=True, arch='x86_64', branch='stable', commit='b' * 12)
        self.assertEqual(package_key(queued), package_key(actual))
        self.assertIsNone(queued.target_commit)
        for full, short, expected in [('a', 'a', Outcome.SKIPPED), ('b', 'b', Outcome.SUCCESS),
                                      ('c', 'b', Outcome.UNKNOWN), (None, 'b', Outcome.UNKNOWN)]:
            watcher = Mock(should_stop=lambda: False)
            rows = [{'ref': queued.ref, 'origin': 'fixture', 'commit': short * 12}]
            with (patch('dylathleen.gems.flatpak.controller.inventory', return_value=rows),
                  patch('dylathleen.gems.flatpak.controller.flatpak.get_commit', return_value=full and full * 64)):
                manager._upgrade_outcomes('user', [queued], True, watcher)
            watcher.finish_items.assert_called_once_with((queued,), expected)

        worker = CustomAction(manager, {}, Mock(manager_method='full_update'))
        worker.set_operation_queue([queued])
        with (patch('dylathleen.gems.flatpak.controller.inventory', return_value=[
                {'ref': queued.ref, 'origin': 'fixture', 'commit': 'b' * 12}]),
              patch('dylathleen.gems.flatpak.controller.flatpak.get_commit', return_value='b' * 64)):
            self.assertTrue(manager._upgrade_outcomes('user', [queued], True, worker, global_update=True))
        self.assertEqual({package_key(actual): upgrade_build(actual, target=False)}, worker.successful_upgrades(worker._builds))

    def test_global_update_keeps_native_command_and_counts_verified_scopes(self):
        from dylathleen.api.progress import Outcome
        from dylathleen.gems.flatpak.controller import FlatpakManager
        from dylathleen.gems.flatpak.model import FlatpakApplication

        manager = FlatpakManager(Mock())
        package = FlatpakApplication(id='org.example.Fixture', name='Fixture', installation='user', origin='test',
                                     ref='app/org.example.Fixture/x86_64/stable', commit='a', target_commit='b')
        watcher = Mock(should_stop=lambda: False)
        with (patch.object(manager, '_installed_updates', return_value={'user': [package]}),
              patch('dylathleen.gems.flatpak.controller.flatpak.get_version', return_value=(1, 12, 7)),
              patch('dylathleen.gems.flatpak.controller.flatpak.full_update') as full,
              patch.object(transaction, 'run_cli', return_value=(True, '')) as run,
              patch('dylathleen.gems.flatpak.controller.inventory', return_value=[
                  {'ref': package.ref, 'origin': 'test', 'commit': 'b'}])):
            self.assertTrue(manager.full_update(None, watcher))
        full.assert_called_once_with((1, 12, 7))
        run.assert_called_once_with(full.return_value, watcher)
        watcher.finish_items.assert_called_once_with((package,), Outcome.SUCCESS)
