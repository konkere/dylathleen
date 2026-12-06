from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import dbus
from dbus import DBusException

from dylathleen.daemon import client
from dylathleen.daemon.service import Backend
from dylathleen.gems.bin.client import BinRegistry
from dylathleen.gems.bin.controller import BinManager
from dylathleen.gems.debget import client as debget_client
from dylathleen.gems.debget.controller import DebGetManager


class AuthorizationTest(TestCase):
    def test_denial_is_reported_without_retry(self):
        denied = DBusException('Authorization unavailable or denied', name=client.NAME + '.Denied')
        for hint in ('', 'Polkit terminal authentication requires a TTY.'):
            with self.subTest(hint=hint), patch.object(client.tty_agent, 'failure_hint', return_value=hint):
                method = Mock(side_effect=denied)
                with self.assertRaises(client.AuthorizationDenied) as error:
                    client._authorized_call(method, 'upgrade')
                self.assertEqual(str(error.exception), '\n'.join(filter(None, (str(denied), hint))))
                method.assert_called_once_with('upgrade')

    def test_other_dbus_errors_are_preserved(self):
        failure = DBusException('Package update failed', name=client.NAME + '.Failed')
        with self.assertRaises(DBusException) as error:
            client._authorized_call(Mock(side_effect=failure))
        self.assertIs(error.exception, failure)

    def test_managers_receive_the_authorization_error(self):
        denied = client.AuthorizationDenied('Authorization unavailable or denied')
        with patch.object(client, 'change_bin', side_effect=denied):
            with self.assertRaises(client.AuthorizationDenied):
                BinRegistry(system=True).migrate('/usr/local/bin')
        with patch.object(client, 'debget', side_effect=denied):
            with self.assertRaises(client.AuthorizationDenied):
                debget_client.invoke({'operation': 'recipe'}, Mock(), Mock())

    def test_upgrade_stops_on_denial_and_continues_after_package_error(self):
        items = [SimpleNamespace(pkg=SimpleNamespace(deb_name=name, path=name)) for name in ('first', 'second')]
        requirements = SimpleNamespace(to_upgrade=items)
        for manager_class, operation in ((BinManager, '_update'), (DebGetManager, '_native')):
            for failure, packages in ((client.AuthorizationDenied('Denied'), ['first']),
                                      (OSError('Update failed'), ['first', 'second'])):
                with self.subTest(manager=manager_class.__name__, failure=failure):
                    manager = manager_class.__new__(manager_class)
                    manager._error = Mock()
                    watcher = Mock(should_stop=Mock(return_value=False))
                    update = Mock(side_effect=[failure, None])
                    setattr(manager, operation, update)
                    if manager_class is DebGetManager:
                        manager.i18n = {}
                    with patch('dylathleen.gems.debget.controller.catalogue.registered', return_value=packages):
                        if isinstance(failure, client.AuthorizationDenied):
                            with self.assertRaises(client.AuthorizationDenied):
                                manager.upgrade(requirements, None, watcher)
                            manager._error.assert_not_called()
                        else:
                            self.assertFalse(manager.upgrade(requirements, None, watcher))
                            manager._error.assert_called_once()
                            self.assertIn(str(failure), str(manager._error.call_args.args[1]))
                    if manager_class is DebGetManager:
                        self.assertEqual([entry.args[3].deb_name for entry in update.call_args_list], packages)
                        self.assertEqual([entry.args[0] for entry in update.call_args_list], ['upgrade-selected'] * len(packages))
                    else:
                        self.assertEqual([entry.args[0].deb_name for entry in update.call_args_list], packages)

    def test_scoped_system_upgrade_checks_policy_once_and_closes_the_bus(self):
        api = Mock()
        with patch.object(dbus, 'SystemBus') as bus, patch.object(client, 'interface', return_value=api):
            with client.upgrade_session({'deb-get': ['first', 'second'], 'bin': ['/usr/local/bin/tool']}):
                self.assertIs(client._upgrade_session.get().api, api)
            self.assertIsNone(client._upgrade_session.get())
        api.BeginUpgrade.assert_called_once_with(['first', 'second'], ['/usr/local/bin/tool'], signature='asas', timeout=125)
        bus.return_value.close.assert_called_once_with()

    def test_expired_upgrade_authorizes_only_the_remaining_selection(self):
        first, renewed = Mock(), Mock()
        key = '/usr/local/bin/tool'
        with patch.object(dbus, 'SystemBus'), patch.object(client, 'interface', side_effect=(first, renewed)), \
                patch.object(client.time, 'monotonic', return_value=100) as now:
            with client.upgrade_session({'deb-get': ['first'], 'bin': [key]}):
                session = client._upgrade_session.get()
                session.start('deb-get', 'first', 'DebGet')
                now.return_value = session.expires_at + 1
                session.start('bin', key, 'Bin')
                with self.assertRaises(client.AuthorizationDenied):
                    session.start('deb-get', 'first', 'DebGet')
        first.BeginUpgrade.assert_called_once_with(['first'], [key], signature='asas', timeout=125)
        renewed.BeginUpgrade.assert_called_once_with([], [key], signature='asas', timeout=125)
        first.DebGet.assert_called_once_with()
        renewed.Bin.assert_called_once_with()

    def test_server_limits_each_authorized_connection_to_selected_targets_once(self):
        backend = Backend.__new__(Backend)
        backend.upgrades = {}
        backend.active = None
        backend.bus = Mock()
        backend.authorize = Mock(side_effect=lambda sender, success, failure, begin: success(*begin()))
        sender = ':1.23'
        binary = '/usr/local/bin/tool'
        backend.BeginUpgrade(['first', 'second'], [binary], sender, Mock(), Mock(),
                             message=Mock(get_signature=lambda: 'asas'))
        backend.authorize.assert_called_once()
        start = Mock(return_value=4)
        for who, kind, key in ((':1.24', 'bin', binary), (sender, 'deb-get', 'other'), (sender, 'bin', 'first')):
            with self.assertRaisesRegex(DBusException, 'no longer available'):
                backend.use_upgrade(who, kind, key, start)
        start.assert_not_called()
        backend.active = 1
        with self.assertRaisesRegex(DBusException, 'Another system operation'):
            backend.use_upgrade(sender, 'bin', binary, start)
        start.assert_not_called()
        backend.active = None
        self.assertEqual(4, backend.use_upgrade(sender, 'bin', binary, start))
        with self.assertRaisesRegex(DBusException, 'no longer available'):
            backend.use_upgrade(sender, 'bin', binary, start)
        self.assertEqual(4, backend.use_upgrade(sender, 'deb-get', 'first', start))
        backend.connection_changed(sender, sender, '')
        with self.assertRaisesRegex(DBusException, 'no longer available'):
            backend.use_upgrade(sender, 'deb-get', 'second', start)
        self.assertEqual(2, start.call_count)
        backend.authorize.assert_called_once()
