from collections import defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from dylathleen.gems.debget import catalogue
from dylathleen.gems.debget.controller import DebGetManager
from dylathleen.gems.debget.privileged import DebGetError


class DebGetTransactionStateTest(TestCase):
    def setUp(self):
        context = Mock()
        context.i18n = defaultdict(lambda: 'Label')
        self.manager = DebGetManager(context)
        self.manager._save_log = Mock()
        self.manager._config = Mock(return_value={'include_unsupported': False})
        self.manager.launcher.saved_profiles = Mock(return_value={})
        self.watcher = Mock()
        self.state = {}
        self.refresh = self.patch('backend.refresh', return_value=({'debget': {}}, ''))
        self.load = self.patch('backend.load', side_effect=lambda: {'debget': self.state.copy()})
        source = 'PRETTY_NAME=TurboJedi\nget_github_releases "example/TurboJedi" latest'
        recipe = catalogue.Recipe('turbojedi', '01-main', source, catalogue.fields(source))
        recipe.compatible = Mock(return_value=True)
        self.patch('catalogue.read_catalogue', return_value={'turbojedi': [recipe]})
        self.patch('catalogue.machine', return_value=('amd64', 'jammy', 'ubuntu'))
        self.patch('catalogue.registered', side_effect=lambda: {name: row[2] for name, row in self.state.items()})
        self.patch('catalogue.installed_versions',
                   side_effect=lambda names: {name: self.state[name][:2] for name in names if name in self.state})
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.paths = tuple(str(Path(directory.name) / n) for n in ('turbojedi', 'turbojedi-mcp.py'))
        for path in map(Path, self.paths):
            path.touch(mode=0o755)
        self.patch('catalogue.installed_files', return_value=self.paths)
        self.patch('DesktopCatalogue', return_value=Mock(matching=Mock(return_value=())))
        self.invoke = self.patch('client.invoke', side_effect=self.native)
        self.manager.read_installed(None, -1, False, None, False)

    def patch(self, name, **kwargs):
        patcher = patch('dylathleen.gems.debget.controller.' + name, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def native(self, request, *args):
        if request['action'] == 'install':
            self.state['turbojedi'] = ('1.0', 'installed', 'github')
        elif request['action'] == 'remove':
            self.state.pop('turbojedi')
        return [], []

    def test_manual_update_always_calls_native_backend(self):
        self.watcher.request_confirmation.return_value = True
        self.assertTrue(self.manager.check_updates(None, self.watcher))
        self.assertTrue(self.manager.check_updates(None, self.watcher))
        self.assertEqual(['update', 'update'], [call.args[0]['action'] for call in self.invoke.call_args_list])

    def test_install_info_settings_and_remove_search_without_refresh(self):
        pkg, = self.manager.search('turbojedi', None, -1).new
        result = self.manager.install(pkg, None, None, self.watcher)
        self.assertTrue(result.success)
        installed, = result.installed
        self.assertTrue(installed.installed)
        self.assertTrue(installed.can_be_uninstalled())
        self.assertEqual(self.manager.get_info(installed)['binary_path'], self.paths[0])

        def inspect(components, **settings):
            _, binary, _ = components[0].components
            self.assertEqual(binary.get_value(), self.paths[0])
            self.assertEqual(binary.suggestions, list(self.paths))
            return False

        self.watcher.request_confirmation.side_effect = inspect
        self.assertFalse(self.manager.configure_launch(installed, None, self.watcher))
        self.watcher.request_confirmation.side_effect = None
        self.assertTrue(self.manager.uninstall(installed, None, self.watcher, None).success)
        search = self.manager.search('turbojedi', None, -1)
        self.assertFalse(search.installed)
        self.assertTrue(search.new[0].can_be_installed())
        self.refresh.assert_called_once_with(False)

    def test_declined_and_failed_operations_leave_installed_snapshot(self):
        pkg, = self.manager.search('turbojedi', None, -1).new
        installed, = self.manager.install(pkg, None, None, self.watcher).installed
        self.watcher.request_confirmation.return_value = False
        self.assertFalse(self.manager.uninstall(installed, None, self.watcher, None).success)
        self.watcher.request_confirmation.return_value = True
        self.invoke.side_effect = DebGetError('APT did not remove the package')
        self.assertFalse(self.manager.uninstall(installed, None, self.watcher, None).success)
        self.assertEqual(len(self.manager.search('turbojedi', None, -1).installed), 1)
        self.load.assert_called_once()
