from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import dbus
from PyQt5.QtWidgets import QApplication, QWidget

from dylathleen.api.abstract.controller import UpgradeRequirement
from dylathleen.api.abstract.view import MessageType
from dylathleen.api.progress import package_key
from dylathleen.daemon import client
from dylathleen.api.exception import OperationOutcomeUnknown
from dylathleen.gems.appimage.controller import AppImageManager
from dylathleen.gems.bin.controller import BinManager
from dylathleen.gems.debget.client import Cancelled
from dylathleen.gems.debget.controller import DebGetManager
from dylathleen.gems.flatpak import VERSION_1_12
from dylathleen.gems.flatpak.controller import FlatpakManager
from dylathleen.gems.snap.controller import SnapManager
from dylathleen.view.core.config import CoreConfigManager
from dylathleen.view.core.controller import GenericSoftwareManager
from dylathleen.view.qt.thread import UpgradeSelected
from dylathleen.view.qt.view_model import PackageView
from dylathleen.view.util.translation import I18n, get_locale_keys


class Package:
    def __init__(self, backend, index):
        self.gem_name = backend
        self.id = self.name = self.deb_name = f'{backend}-{index}'
        self.key = self.path = f'/usr/local/bin/{self.name}'
        self.version = '1'
        self.latest_version = '2'
        self.installed = self.update = self.system = True
        self.ignored = self.runtime = self.partial = self.update_component = self.pinned = False
        self.ref = f'app/org.example.{self.name}/x86_64/stable'
        self.installation = 'user'
        self.current_release = {'size': 1}
        self.update_candidate = ('source', 'release', SimpleNamespace(size=2))
        self.status = None

    def can_be_updated(self):
        return True

    def is_update_ignored(self):
        return self.ignored

    def get_type_icon_path(self):
        return None

    get_disk_icon_path = get_type_icon_path

    def get_name_tooltip(self):
        return self.name

    def get_type(self):
        return self.gem_name

    def update_version_label(self, i18n):
        return None


class BulkUpgradeTest(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(['test', '-platform', 'offscreen'])

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        directory = Path(stack.enter_context(TemporaryDirectory()))
        self.api = Mock()
        stack.enter_context(patch.object(dbus, 'SystemBus'))
        stack.enter_context(patch.object(client, 'interface', return_value=self.api))
        stack.enter_context(patch('dylathleen.view.qt.thread.user.is_root', return_value=False))
        stack.enter_context(patch('dylathleen.view.core.config.FILE_PATH', str(directory / 'config.yml')))
        self.config = CoreConfigManager().get_default_config()
        self.config['updates']['ask_for_reboot'] = True  # Legacy settings must not prompt after a successful upgrade.
        self.config['disk']['trim']['after_upgrade'] = None
        CoreConfigManager().save_config(self.config)
        self.directory = directory

        self.i18n = I18n('en', get_locale_keys('en')[1], 'en', {})
        context = Mock(i18n=self.i18n)
        self.packages = {}
        managers = []
        for name, cls in (('debget', DebGetManager), ('bin', BinManager), ('snap', SnapManager),
                          ('flatpak', FlatpakManager), ('appimage', AppImageManager)):
            manager = cls.__new__(cls)
            manager.i18n = self.i18n
            manager.logger = context.logger
            manager.can_work = Mock(return_value=(True, None))
            manager.is_enabled = Mock(return_value=True)
            package_type = type(name.capitalize(), (Package,), {})
            manager.get_managed_types = Mock(return_value={package_type})
            self.packages[name] = [PackageView(package_type(name, i), self.i18n) for i in range(4)]
            self.packages[name][2].model.ignored = True
            self.packages[name][3].update_checked = False
            managers.append(manager)
        self.debget, self.bin, self.snap, self.flatpak, self.appimage = managers
        self.manager = GenericSoftwareManager(managers, context, self.config)
        stack.enter_context(patch('dylathleen.gems.debget.controller.catalogue.registered',
                                  return_value={p.name for p in self.packages['debget']}))
        stack.enter_context(patch('dylathleen.gems.flatpak.preview.download_bounds', return_value={}))
        stack.enter_context(patch('dylathleen.gems.flatpak.controller.flatpak.get_version', return_value=VERSION_1_12))
        stack.enter_context(patch('dylathleen.gems.flatpak.transaction.run_user', return_value=None))
        self.flat_update = stack.enter_context(patch('dylathleen.gems.flatpak.controller.flatpak.update'))
        self.flat_handler = stack.enter_context(patch('dylathleen.gems.flatpak.transaction.ProcessHandler'))
        self.flat_handler.return_value.handle_simple.return_value = (True, '')
        for view in self.packages['flatpak']:
            view.model.origin = 'fixture'
            view.model.commit = '1'
            view.model.target_commit = '2'
        stack.enter_context(patch('dylathleen.gems.flatpak.controller.inventory', return_value=[
            {'ref': view.model.ref, 'origin': view.model.origin, 'commit': view.model.target_commit}
            for view in self.packages['flatpak']
        ]))
        self.flatpak._make_exports_dir = Mock(return_value=True)
        self.debget._error = Mock()
        self.debget._native = Mock(side_effect=self.assert_debget_scope)
        self.bin._update = Mock(side_effect=self.assert_bin_scope)
        self.snap._ignored_updates = Mock(return_value=set())
        self.snap._refresh = Mock(return_value=True)
        self.appimage._set_artifact = Mock()
        self.appimage._replace_version = Mock(return_value=True)

    def assert_debget_scope(self, verb, watcher, password, pkg):
        self.assertEqual('upgrade-selected', verb)
        self.assertIsNone(password)
        self.assertIs(client._upgrade_session.get().api, self.api)

    def assert_bin_scope(self, pkg, watcher, password):
        self.assertIs(client._upgrade_session.get().api, self.api)
        return '2'

    def test_failed_trim_keeps_the_acronym_and_reports_an_error(self):
        worker = Mock(i18n=self.i18n)
        with patch('dylathleen.view.qt.thread.ProcessHandler') as handler, \
                patch('dylathleen.view.qt.thread.SimpleProcess'):
            handler.return_value.handle_simple.return_value = (False, '')
            UpgradeSelected._trim_disk(worker, None)
        worker.change_status.assert_called_once_with('Optimizing disc (TRIM)...')
        worker.show_message.assert_called_once_with(title='Error', body=self.i18n['action.disk_trim.error'],
                                                    type_=MessageType.ERROR)

    def run_upgrade(self, groups, *, approve=True, sudo=True, explicit=False, before_run=None,
                    on_confirm=None, on_password=None):
        selected = [view for name in groups for view in self.packages[name]]
        if explicit:
            selected = [selected[-1]]
        window = QWidget()
        worker = UpgradeSelected(self.manager, Mock(is_available=lambda: True), self.i18n, window)
        worker.prepare_packages(selected, explicit)
        worker.UPGRADE_LOGS_DIR = str(self.directory)
        worker.SUMMARY_FILE = str(self.directory / '{}_summary.txt')
        dialogs, passwords, results = [], [], []

        def confirm(request):
            dialogs.append(request)
            if on_confirm:
                on_confirm()
            worker.confirm(approve)

        def password():
            passwords.append(True)
            if on_password:
                on_password(worker)
            worker.set_root_password(sudo, 'test')

        worker.signal_confirmation.connect(confirm)
        worker.signal_root_password.connect(password)
        worker.signal_finished.connect(results.append)
        if before_run:
            before_run(selected)
        worker.run()
        self.assertIsNone(worker.root_password)
        self.assertIsNone(client._upgrade_session.get())
        self.assertEqual(1, len(results))
        return results[0], dialogs, passwords

    def test_selected_updates_across_all_managers_use_one_summary_and_one_broker_authorization(self):
        result, dialogs, passwords = self.run_upgrade(self.packages)
        self.assertTrue(result['success'])
        self.assertEqual(10, result['updated'])
        self.assertEqual(5, len(result['types']))
        self.assertEqual(1, len(dialogs))
        self.assertEqual(1, len(passwords))  # Snap's independent sudo policy.
        self.api.BeginUpgrade.assert_called_once_with(
            ['debget-0', 'debget-1'], ['/usr/local/bin/bin-0', '/usr/local/bin/bin-1'], signature='asas', timeout=125)
        self.assertEqual(['debget-0', 'debget-1'], [c.args[3].name for c in self.debget._native.call_args_list])
        self.assertEqual(['bin-0', 'bin-1'], [c.args[0].name for c in self.bin._update.call_args_list])
        self.assertEqual((('snap-0', 'snap-1'), 'test'), self.snap._refresh.call_args.args[:2])
        self.flat_update.assert_called_once_with(tuple(p.model.ref for p in self.packages['flatpak'][:2]),
                                                 'user', VERSION_1_12, related=True, deps=True)
        self.assertEqual(['appimage-0', 'appimage-1'], [c.args[0].name for c in self.appimage._replace_version.call_args_list])

    def test_single_explicit_update_and_multi_package_runs_of_each_manager(self):
        for name in self.packages:
            for explicit in (True, False):
                with self.subTest(name=name, explicit=explicit):
                    self.api.reset_mock()
                    result, dialogs, passwords = self.run_upgrade([name], explicit=explicit)
                    self.assertTrue(result['success'])
                    self.assertEqual(1 if explicit else 2, result['updated'])
                    self.assertEqual(1, len(dialogs))
                    self.assertEqual(int(name == 'snap'), len(passwords))
                    self.assertEqual(int(name in ('debget', 'bin')), self.api.BeginUpgrade.call_count)

    def test_confirmed_targets_survive_changes_to_selection_and_backend_requirements(self):
        packages = self.packages['debget']
        original_requirements = self.debget.get_upgrade_requirements([row.model for row in packages[:2]], None, Mock())

        def change_selection(selected):
            packages[0].update_checked = False
            packages[3].update_checked = True
            selected.clear()

        def change_backend_requirements():
            original_requirements.to_upgrade[0].pkg = packages[2].model
            original_requirements.to_upgrade.append(UpgradeRequirement(packages[3].model))

        with patch.object(self.debget, 'get_upgrade_requirements', return_value=original_requirements) as resolve:
            result, _, _ = self.run_upgrade(self.packages, before_run=change_selection,
                                            on_confirm=change_backend_requirements)

        self.assertEqual([row.model for row in packages[:2]], resolve.call_args.args[0])
        self.assertTrue(result['success'])
        self.assertEqual(10, result['queue'].succeeded)
        self.api.BeginUpgrade.assert_called_once_with(
            ['debget-0', 'debget-1'], ['/usr/local/bin/bin-0', '/usr/local/bin/bin-1'], signature='asas', timeout=125)
        self.assertEqual(['debget-0', 'debget-1'], [call.args[3].name for call in self.debget._native.call_args_list])

    def test_stop_after_password_leaves_the_confirmed_queue_pending_without_authorizing(self):
        def stop(worker):
            worker.stop = True

        result, _, passwords = self.run_upgrade(self.packages, on_password=stop)
        self.assertEqual([True], passwords)
        self.assertTrue(result['cancelled'])
        self.assertFalse(result['types'])
        self.assertEqual(10, result['queue'].pending)
        self.api.BeginUpgrade.assert_not_called()
        self.snap._refresh.assert_not_called()

    def test_declined_summary_or_sudo_does_not_start_the_broker_or_any_packages(self):
        for approve, sudo in ((False, True), (True, False)):
            with self.subTest(approve=approve, sudo=sudo):
                result, dialogs, passwords = self.run_upgrade(self.packages, approve=approve, sudo=sudo)
                self.assertTrue(result['cancelled'])
                self.assertFalse(result['types'])
                self.assertEqual(1, len(dialogs))
                self.assertEqual(int(approve), len(passwords))
                self.api.BeginUpgrade.assert_not_called()
                self.debget._native.assert_not_called()
                self.appimage._replace_version.assert_not_called()

    def test_polkit_denial_stops_the_whole_selection_before_any_writes(self):
        self.api.BeginUpgrade.side_effect = dbus.DBusException('Denied', name=client.NAME + '.Denied')
        result, dialogs, _ = self.run_upgrade(self.packages)
        self.assertTrue(result['cancelled'])
        self.assertFalse(result['types'])
        self.assertEqual(1, len(dialogs))
        self.api.BeginUpgrade.assert_called_once()
        self.debget._native.assert_not_called()
        self.bin._update.assert_not_called()
        self.snap._refresh.assert_not_called()

    def test_failed_package_does_not_stop_later_packages_or_other_managers(self):
        self.debget._native.side_effect = [OSError('package failed'), None]
        result, dialogs, _ = self.run_upgrade(self.packages)
        self.assertEqual(1, len(dialogs))
        self.assertFalse(result['success'])
        self.assertFalse(result['cancelled'])
        self.assertEqual(5, len(result['types']))
        self.assertEqual(2, self.debget._native.call_count)
        self.debget._error.assert_called_once()
        self.assertEqual((9, 1, 0), (result['queue'].succeeded, result['queue'].failed, result['queue'].skipped))
        self.assertNotIn(package_key(self.packages['debget'][0].model), result['upgraded'])
        self.assertIn(package_key(self.packages['debget'][1].model), result['upgraded'])
        self.assertEqual(10, result['queue'].processed)
        self.assertEqual(2, self.appimage._replace_version.call_count)

    def test_declined_native_license_stops_remaining_packages(self):
        self.debget._native.side_effect = Cancelled()
        result, _, _ = self.run_upgrade(self.packages)
        self.assertTrue(result['cancelled'])
        self.assertEqual({type(self.packages['debget'][0].model)}, result['types'])
        self.debget._native.assert_called_once()
        self.bin._update.assert_not_called()

    def test_unknown_snap_outcome_is_reported_without_stopping_other_managers(self):
        for view in self.packages['snap']:
            view.model.target_revision = '99'
        self.snap._refresh.side_effect = OperationOutcomeUnknown()
        result, _, _ = self.run_upgrade(self.packages)
        self.assertTrue(result['unknown'])
        for view in self.packages['snap']:
            self.assertNotIn(package_key(view.model), result['upgraded'])
        self.assertFalse(result['success'])
        self.assertFalse(result['cancelled'])
        self.assertEqual(2, self.appimage._replace_version.call_count)

    def test_debget_custom_bulk_action_lists_the_recipes_and_authorizes_once(self):
        self.debget._refresh = Mock()
        self.debget._read_apps = Mock(return_value=[view.model for view in self.packages['debget'][:3]])
        watcher = Mock(should_stop=lambda: False, request_confirmation=lambda **_: True)
        with patch.object(self.debget, '_ask', wraps=self.debget._ask) as confirm:
            self.assertTrue(self.debget.bulk_upgrade(None, watcher))
        confirm.assert_called_once()
        preview, = confirm.call_args.args[2]
        self.assertEqual(['debget-0', 'debget-1'], [req.pkg.deb_name for req in preview.requirements])
        self.api.BeginUpgrade.assert_called_once_with(['debget-0', 'debget-1'], (), signature='asas', timeout=125)
        self.assertEqual(2, self.debget._native.call_count)

    def test_debget_custom_confirmation_preserves_the_listed_targets(self):
        first, second, *_ = [row.model for row in self.packages['debget']]
        selected = [first, second]
        watcher = Mock(should_stop=lambda: False)

        def confirm(**_):
            selected.clear()
            return True

        watcher.request_confirmation.side_effect = confirm
        self.assertTrue(self.debget._confirm_upgrade(selected, watcher))
        watcher.set_operation_queue.assert_called_once_with((first, second))
        self.api.BeginUpgrade.assert_called_once_with(['debget-0', 'debget-1'], (), signature='asas', timeout=125)

    def test_stop_after_debget_custom_confirmation_keeps_the_queue_pending(self):
        packages = [row.model for row in self.packages['debget'][:2]]
        watcher = Mock(should_stop=lambda: True, request_confirmation=lambda **_: True)
        self.assertFalse(self.debget._confirm_upgrade(packages, watcher))
        watcher.set_operation_queue.assert_called_once_with(tuple(packages))
        self.api.BeginUpgrade.assert_not_called()
        self.debget._native.assert_not_called()
