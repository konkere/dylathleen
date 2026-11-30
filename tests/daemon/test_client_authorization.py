from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from dbus import DBusException

from dylathleen.daemon import client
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
        requirements = SimpleNamespace(to_upgrade=[SimpleNamespace(pkg=name) for name in ('first', 'second')])
        for manager_class, operation in ((BinManager, '_update'), (DebGetManager, '_transaction')):
            for failure, packages in ((client.AuthorizationDenied('Denied'), ['first']),
                                      (OSError('Update failed'), ['first', 'second'])):
                with self.subTest(manager=manager_class.__name__, failure=failure):
                    manager = manager_class.__new__(manager_class)
                    manager._error = Mock()
                    watcher = Mock(should_stop=Mock(return_value=False))
                    update = Mock(side_effect=[failure, None])
                    setattr(manager, operation, update)
                    self.assertFalse(manager.upgrade(requirements, None, watcher))
                    self.assertEqual([entry.args[0] for entry in update.call_args_list], packages)
                    if manager_class is DebGetManager:
                        self.assertEqual([entry.args[1] for entry in update.call_args_list], ['upgrade-one'] * len(packages))
                    manager._error.assert_called_once_with(watcher, failure)
