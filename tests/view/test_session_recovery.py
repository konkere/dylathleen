import os
import signal
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from dylathleen.session import recovery
from dylathleen.session.ipc import Scope, Subscription
from dylathleen.session.service import Session


class RecoveryTest(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = patch.dict(os.environ, {'XDG_RUNTIME_DIR': tmp.name, 'DISPLAY': ':75.1',
                                      'XDG_SESSION_ID': 'test-session', 'HOME': tmp.name,
                                      'XAUTHORITY': str(Path(tmp.name) / 'private authority')}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.scope = Scope()

    def test_transient_unit_has_its_own_display_and_limited_restarts(self):
        os.environ['UNRELATED_SETTING'] = 'unrelated'
        args = recovery.command(self.scope, ['/usr/bin/dylathleen-session', '--icons', '--offline'])
        self.assertIn('--user', args)
        self.assertIn('--collect', args)
        self.assertIn('--property=Restart=on-failure', args)
        self.assertIn('--property=RestartSec=1s', args)
        self.assertIn('--property=StartLimitBurst=4', args)
        self.assertIn('--property=StartLimitIntervalSec=60s', args)
        self.assertIn('--setenv=DISPLAY=:75.1', args)
        self.assertIn('--setenv=XAUTHORITY=' + os.environ['XAUTHORITY'], args)
        self.assertNotIn('UNRELATED_SETTING', ' '.join(args))
        unset = next(option for option in args if option.startswith('--property=UnsetEnvironment='))
        self.assertIn('XDG_DATA_HOME', unset)
        self.assertNotIn('XAUTHORITY', unset)
        self.assertEqual(['--icons', '--offline'], args[-2:])
        self.assertEqual(recovery.unit(self.scope), recovery.unit(Scope()))
        with patch.dict(os.environ, DISPLAY=':75'):
            self.assertNotEqual(recovery.unit(self.scope), recovery.unit(Scope()))

    @patch('dylathleen.session.recovery.supervise')
    @patch('dylathleen.session.recovery.forward')
    @patch('dylathleen.session.recovery.subprocess.run')
    def test_no_fallback_owner_on_duplicate_or_rejected_unit(self, run, forward, supervise):
        with patch.object(Path, 'is_socket', return_value=True), patch('os.access', return_value=True):
            run.return_value = subprocess.CompletedProcess([], 1, stderr=b'unit exists')
            forward.return_value = True
            recovery.start(self.scope, Mock())
            forward.assert_called_once()
            forward.return_value = False
            with self.assertRaises(SystemExit), self.assertLogs(recovery.LOG, 'ERROR'):
                recovery.start(self.scope, Mock())
            supervise.assert_not_called()

    def test_restart_keeps_mode_changes_but_new_login_ignores_them(self):
        intent = recovery.Intent(self.scope, 'one')
        self.assertIsNone(intent.saved)
        intent.save(background=False, offline=True, auto=False, tray=False)
        self.assertEqual(0o600, intent.path.stat().st_mode & 0o777)
        self.assertEqual(intent.saved, recovery.Intent(self.scope, 'one').saved)
        intent.save(background=True, offline=False, auto=True, tray=False)
        self.assertEqual(intent.saved, recovery.Intent(self.scope, 'one').saved)
        self.assertIsNone(recovery.Intent(self.scope, 'two').saved)

    def test_reconnecting_tray_cannot_start_service_after_a_deliberate_stop(self):
        scope = Mock()
        scope.connect.side_effect = ConnectionRefusedError()
        with patch('dylathleen.session.ipc.launch') as launch, patch('dylathleen.session.ipc.QFileSystemWatcher'):
            auto = Subscription(scope, Mock(), offline=False, automatic=True)
            auto.connect()
            launch.assert_not_called()
            manual = Subscription(scope, Mock(), offline=False, automatic=False)
            launch.assert_called_once_with('dylathleen-session', '--attach')
            for _ in range(10):
                manual.connect()
            self.assertEqual(1, launch.call_count)

    def test_hidden_tray_is_not_recreated_and_offline_client_gets_time_to_reconnect(self):
        owner = Mock(allowed=True, background=True, offline=False, auto=True, awaiting_tray=True,
                     prefs=dict(tray=True, updates=True), peers={})
        with patch('dylathleen.session.service.legacy_running', return_value=False), \
                patch('dylathleen.session.service.launch') as launch:
            Session.configure(owner)
            self.assertFalse(owner.checks)
            owner.awaiting_tray = False
            owner.peers[1] = (None, b'offline')
            Session.configure(owner)
            self.assertFalse(owner.checks)
            owner.peers.clear()
            Session.configure(owner)
            self.assertTrue(owner.checks)
            launch.assert_not_called()

    @patch('dylathleen.session.recovery.time.sleep')
    @patch('dylathleen.session.recovery.subprocess.run')
    def test_managerless_exit_status_and_burst_limit(self, run, sleep):
        for status in (0, -signal.SIGTERM, -signal.SIGINT, -signal.SIGHUP, -signal.SIGPIPE):
            run.return_value.returncode = status
            recovery.supervise(['owner'])
        self.assertEqual(5, run.call_count)
        sleep.assert_not_called()
        run.reset_mock()
        run.side_effect = [Mock(returncode=code) for code in (-signal.SIGKILL, 1, -signal.SIGABRT, 2)]
        with self.assertRaises(SystemExit), self.assertLogs(recovery.LOG, 'ERROR'):
            recovery.supervise(['owner'])
        self.assertEqual(4, run.call_count)
