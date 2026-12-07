from unittest import TestCase
from unittest.mock import Mock, patch

from dbus import DBusException

from dylathleen.commons.command_launcher import LauncherError
from dylathleen.daemon import client
from dylathleen.daemon.protocol import NAME
from dylathleen.daemon.service import Backend
from dylathleen.gems.appimage.launchers import AppImageTarget
from dylathleen.gems.flatpak.launchers import FlatpakTarget


class SystemFlatpakLauncherTest(TestCase):
    def setUp(self):
        self.backend = Backend.__new__(Backend)
        self.backend.bus = Mock(get_unix_user=Mock(return_value=701))
        self.backend.start = Mock(side_effect=lambda label, run: (run(), 42)[1])
        self.target = FlatpakTarget('user', 'org.gnome.gedit', 'x86_64', 'stable')
        self.success, self.failure = Mock(), Mock()
        self.message = Mock(get_signature=Mock(return_value='sssssb'))
        self.store_patch = patch('dylathleen.daemon.service.LauncherStore.system')
        self.store = self.store_patch.start().return_value
        self.addCleanup(self.store_patch.stop)

    def invoke(self, action, name='', previous='', revision='', ssh=False):
        return self.backend.FlatpakLauncher(action, self.target.key, name, previous, revision, ssh, ':1.30',
                                            self.success, self.failure, message=self.message)

    def authorize(self):
        self.backend.authorize = Mock(side_effect=lambda sender, success, failure, begin: success(*begin()))

    def test_allowed_save_derives_owner_and_script_inside_service(self):
        self.authorize()
        self.invoke('save', 'gedit-test', ssh=True)
        self.backend.authorize.assert_called_once()
        self.backend.bus.get_unix_user.assert_called_once_with(':1.30')
        self.store.save.assert_called_once_with('gedit-test', self.target.key, 701, True, self.target.script(True), '', '')
        self.success.assert_called_once_with(42)

    def test_polkit_denial_does_not_start_or_mutate(self):
        self.backend.authorize = Mock(side_effect=lambda sender, success, failure, start: failure('denied'))
        self.invoke('save', 'gedit-test')
        self.backend.start.assert_not_called()
        self.backend.bus.get_unix_user.assert_not_called()
        self.assertEqual(self.store.mock_calls, [])
        self.failure.assert_called_once_with('denied')

    def test_client_surfaces_denial(self):
        api = Mock()
        api.FlatpakLauncher.side_effect = DBusException('denied', name=NAME + '.Denied')
        with patch.object(client, 'interface', return_value=api), self.assertRaises(client.AuthorizationDenied):
            client.change_launcher('save', self.target, 'gedit-test')
        api.FlatpakLauncher.assert_called_once_with('save', self.target.key, 'gedit-test', '', '', False,
                                                    signature='sssssb', timeout=125)
        api.GetOperation.assert_not_called()

    def test_rejects_bad_requests_before_polkit(self):
        self.backend.authorize = Mock()
        for action, name, previous, revision, ssh in (
                ('exec', '', '', '', False), ('save', 'gedit-test/../sh', '', '', False),
                ('save', 'gedit-test', 'old', '', False), ('save', 'gedit-test', '', 32 * 'a', False),
                ('remove', 'gedit-test', '', 'invalid', False), ('prune', '', '', '', True)):
            with self.subTest(action=action, name=name), self.assertRaises((ValueError, LauncherError)):
                self.invoke(action, name, previous, revision, ssh)
        self.message.get_signature.return_value = 'ssssss'
        with self.assertRaises(DBusException):
            self.invoke('save', 'gedit-test')
        self.backend.authorize.assert_not_called()

    def test_explicit_delete_and_prune_from_user_flatpak_use_sender_uid(self):
        self.authorize()
        self.invoke('remove', 'gedit-test', revision=32 * 'a')
        self.store.remove.assert_called_once_with('gedit-test', 32 * 'a', self.target.key, 701)
        self.invoke('prune')
        self.store.prune.assert_called_once_with(self.target.key, 701)

    def test_shared_system_commands_pruned_only_after_verified_removal(self):
        self.authorize()
        self.target = FlatpakTarget('system', self.target.id, self.target.arch, self.target.branch)
        with patch.object(FlatpakTarget, 'system_installed', side_effect=(True, False)):
            self.invoke('prune')
            self.store.prune.assert_not_called()
            self.invoke('prune')
            self.store.prune.assert_called_once_with(self.target.key, None)

    def test_system_save_requires_exact_installed_deployment(self):
        self.authorize()
        self.target = FlatpakTarget('system', self.target.id, self.target.arch, self.target.branch)
        with (patch.object(FlatpakTarget, 'system_installed', return_value=False),
              self.assertRaisesRegex(LauncherError, 'invalid_target')):
            self.invoke('save', 'gedit-test')
        self.store.save.assert_not_called()

    def test_appimage_system_wrapper_binds_caller_and_enables_only_ssh_environment(self):
        self.authorize()
        target = AppImageTarget('a' * 32)
        self.backend.AppImageLauncher('save', target.key, 'demo-short', '', '', True, ':1.30',
                                     self.success, self.failure, message=self.message)
        contents = target.script(True, 701)
        self.assertIn('GDK_BACKEND=x11 QT_QPA_PLATFORM=xcb', contents)
        self.assertNotIn('--socket', contents)
        self.store.save.assert_called_once_with('demo-short', target.key, 701, True, contents, '', '')
        self.backend.AppImageLauncher('prune', target.key, '', '', '', False, ':1.30',
                                     self.success, self.failure, message=self.message)
        self.store.prune.assert_called_once_with(target.key, 701)
