from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from dylathleen.commons.app_launch import LaunchProfiles
from dylathleen.gems.snap import snap
from dylathleen.gems.snap.controller import SnapManager
from dylathleen.view.util.translation import I18n, get_locale_keys


class SnapLaunchTest(TestCase):
    def setUp(self):
        context = Mock()
        context.i18n = I18n('en', get_locale_keys('en')[1], 'en', {})
        self.manager = SnapManager(context)
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.manager.launcher.profiles = LaunchProfiles(self.root / 'launch.json')
        self.snap = self.program(self.root / 'snap')
        for target, value in (('dylathleen.gems.snap.snap.SNAP_MOUNTS', (self.root,)),
                              ('dylathleen.gems.snap.snap.executable_path', Mock(return_value=self.snap)),
                              ('dylathleen.gems.snap.snap.is_installed', Mock(return_value=True)),
                              ('dylathleen.gems.snap.snapd.is_running', Mock(return_value=True))):
            patcher = patch(target, value)
            self.addCleanup(patcher.stop)
            patcher.start()
        patcher = patch('dylathleen.gems.snap.controller.SnapdClient')
        self.addCleanup(patcher.stop)
        self.client = patcher.start().return_value

    @staticmethod
    def program(path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('#!/bin/sh\nexit 0\n')
        path.chmod(0o755)
        return str(path)

    def desktop(self, command, terminal):
        path = self.root / (command + '.desktop')
        wrapper = self.program(self.root / 'bin' / command)
        path.write_text(f'[Desktop Entry]\nType=Application\nName=Sample\n'
                        f'Exec={wrapper} --from-desktop %U\nTerminal={str(terminal).lower()}\n')
        return str(path)

    def inventory(self, name, snap_id, *commands):
        self.client.list_all_snaps.return_value = [{'id': snap_id, 'name': name, 'version': '1', 'type': 'app'}]
        self.client.list_only_apps.return_value = [dict(command, snap=name) for command in commands]
        self.client.list_commands.return_value = self.client.list_only_apps.return_value
        pkg, = self.manager.read_installed(None).installed
        return pkg

    @patch('dylathleen.commons.app_launch.terminal_command', return_value=('/usr/bin/xterm', '-e'))
    @patch('dylathleen.commons.app_launch.os.geteuid', return_value=1000)
    @patch('dylathleen.commons.app_launch.subprocess.Popen')
    def test_btop_uses_a_terminal_without_desktop_metadata(self, spawn, uid, terminal):
        pkg = self.inventory('btop', 'UgRB8x3LtPA9L2Qo4G26ozMRImexxYzM', {'name': 'btop'})
        self.assertTrue(pkg.can_be_run())
        self.manager.launch(pkg)
        self.assertEqual(spawn.call_args.args[0], ['/usr/bin/xterm', '-e', self.snap, 'run', 'btop'])
        self.assertEqual(self.manager.get_info(pkg)['launch_mode'], self.manager.i18n['launch.mode.terminal'])

    @patch('dylathleen.commons.app_launch.terminal_command', return_value=('/usr/bin/xterm', '-e'))
    def test_selects_command_mode_and_arguments_without_replacing_snap_target(self, terminal):
        gui = {'name': 'gui', 'desktop-file': self.desktop('sample.gui', False)}
        console = {'name': 'term', 'desktop-file': self.desktop('sample.term', True)}
        service = {'name': 'daemon', 'daemon': 'simple', 'desktop-file': self.desktop('sample.daemon', False)}
        pkg = self.inventory('sample', 'snap-id', gui, console, service)
        self.assertFalse(pkg.can_be_run())
        self.assertEqual(pkg.launch_state.reason, 'launch.multiple')
        self.assertEqual([name for name, _ in pkg.launch_choices], ['sample.gui', 'sample.term'])

        def confirm(components, **kwargs):
            mode, command, arguments = components[0].components
            mode.value = next(option for option in mode.options if option.value == 'gui')
            command.value = next(option for option in command.options if option.value == 'sample.term')
            arguments.set_value('--message "two words"')
            return True

        self.assertTrue(self.manager.configure_launch(pkg, None, Mock(request_confirmation=confirm)))
        reloaded = self.inventory('sample', 'snap-id', gui, console, service)
        self.assertTrue(reloaded.can_be_run())
        self.assertFalse(reloaded.launch_state.command.terminal)
        self.assertEqual(reloaded.launch_state.command.argv, (self.snap, 'run', 'sample.term', '--message', 'two words'))
        removed = self.inventory('sample', 'snap-id', gui, service)
        self.assertEqual(removed.launch_state.reason, 'launch.command_unavailable')

    def test_command_removed_before_launch_does_not_run_another_target(self):
        pkg = self.inventory('sample', 'snap-id', {'name': 'gui', 'desktop-file': self.desktop('sample.gui', False)})
        self.assertTrue(pkg.can_be_run())
        self.client.list_commands.return_value = [{'snap': 'sample', 'name': 'other'}]
        with patch.object(self.manager.launcher, 'launch') as launch:
            with self.assertRaisesRegex(RuntimeError, 'unavailable'):
                self.manager.launch(pkg)
            launch.assert_not_called()
        self.client.list_commands.assert_called_once_with('sample')
        self.client.session.close.assert_called_once()

    @patch('dylathleen.commons.app_launch.terminal_command', return_value=('/usr/bin/xterm', '-e'))
    def test_desktop_variants_and_missing_mode_are_distinct_from_services(self, terminal):
        for flag in (False, True):
            pkg = self.inventory('sample', 'snap-id', {'name': 'gui', 'desktop-file': self.desktop('sample.gui', flag)})
            self.assertTrue(pkg.can_be_run())
            command = pkg.launch_state.command
            self.assertEqual(command.terminal, flag)
            self.assertEqual(command.argv, (self.snap, 'run', 'sample.gui', '--from-desktop'))
        unknown = self.inventory('sample', 'snap-id', {'name': 'sample'})
        self.assertEqual(unknown.launch_state.reason, 'launch.unknown')
        self.assertEqual(unknown.get_custom_actions()[0].manager_method, 'configure_launch')
        service = self.inventory('sample', 'snap-id', {'name': 'sample', 'daemon': 'simple'})
        self.assertFalse(service.can_be_run())
        self.assertFalse(service.is_application())
        self.assertEqual(service.launch_state.reason, 'snap.launch.services')
        self.assertNotIn('configure_launch', [action.manager_method for action in service.get_custom_actions()])

    def test_yaml_graphical_interfaces_and_daemon_are_used_per_command(self):
        meta = self.root / 'sample/current/meta/snap.yaml'
        meta.parent.mkdir(parents=True)
        meta.write_text('apps:\n  sample:\n    plugs: [display]\n'
                        '  helper:\n    daemon: simple\nplugs:\n  display:\n    interface: wayland\n')
        pkg = self.inventory('sample', 'snap-id', {'name': 'sample'}, {'name': 'helper'})
        self.assertTrue(pkg.can_be_run())
        self.assertFalse(pkg.launch_state.command.terminal)
        self.assertEqual([option for option, _ in pkg.launch_choices], ['sample'])

    def test_search_reads_snapd_inventory_after_removal(self):
        pkg = self.inventory('sample', 'snap-id', {'name': 'sample'})
        self.client.query.return_value = self.client.list_all_snaps.return_value
        self.assertEqual([pkg], self.manager.search('sample', None).installed)
        self.client.list_all_snaps.return_value = []
        self.client.list_only_apps.return_value = []
        result = self.manager.search('sample', None)
        self.assertEqual(result.installed, [])
        self.assertTrue(result.new[0].can_be_installed())
