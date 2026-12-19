import os
import subprocess
import sys
import time
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PyQt5.QtCore import QSize
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication, QPushButton

from dylathleen.api.abstract.model import CustomSoftwareAction
from dylathleen.api.progress import Outcome, package_key
from dylathleen.gems.debget.model import DebGetApplication
from dylathleen.view.core.config import CoreConfigManager
from dylathleen.view.qt.systray import TrayIcon
from dylathleen.view.qt.thread import AsyncAction, CustomAction, UpgradeSelected
from dylathleen.view.qt.window import ManageWindow


class OperationCompletionTest(TestCase):
    def test_cancel_control_interrupts_the_current_worker(self):
        app = QApplication.instance() or QApplication([])
        started = Event()
        stopped = Event()

        class Worker(AsyncAction):
            def run(self):
                started.set()
                deadline = time.monotonic() + 2
                while not self.should_stop() and time.monotonic() < deadline:
                    self.msleep(10)
                if self.should_stop():
                    stopped.set()

        worker = Worker({})
        window = SimpleNamespace(bt_cancel_action=QPushButton(), i18n={'operation.cancel': 'Cancel',
                                                                     'operation.stop_requested': 'Stop requested'})
        window._set_stop_button = lambda key: ManageWindow._set_stop_button(window, key)
        worker.start()
        try:
            self.assertTrue(started.wait(1))
            ManageWindow._enable_cancel_action(window, worker)
            ManageWindow._cancel_package_action(window)
            self.assertTrue(stopped.wait(1))
            self.assertFalse(window.bt_cancel_action.isEnabled())
        finally:
            self.assertTrue(worker.wait(2500))
            window.bt_cancel_action.close()
            app.processEvents()

    def test_custom_action_always_notifies_and_releases_password(self):
        manager = Mock()
        manager.execute_custom_action.side_effect = RuntimeError('action failed')
        action = CustomSoftwareAction('label', 'status', None, 'execute', True)
        worker = CustomAction(manager, {'operation.unexpected_error': 'Error'}, action, root_password='fixture')
        results = []
        worker.signal_finished.connect(results.append)
        worker.run()
        self.assertEqual(len(results), 1)
        self.assertFalse(results[0]['success'])
        self.assertEqual(results[0]['error'], 'operation.unexpected_error')
        self.assertIsNone(worker.root_pwd)
        self.assertIsNone(worker.custom_action)

    def test_custom_upgrade_preserves_only_successful_targets(self):
        packages = [DebGetApplication(name, None, ('1', 'installed'), 'github', '2', {}) for name in ('a', 'b')]

        def execute(watcher, **kwargs):
            watcher.set_operation_queue(iter(packages))
            watcher.finish_items(packages[:1], Outcome.SUCCESS)
            watcher.finish_items(packages[1:], Outcome.UNKNOWN)
            return False

        manager = Mock()
        manager.execute_custom_action.side_effect = execute
        action = CustomSoftwareAction('label', 'status', None, 'bulk_upgrade', True)
        worker = CustomAction(manager, {}, action)
        results = []
        worker.signal_finished.connect(results.append)
        worker.run()
        self.assertEqual({package_key(packages[0]): '2'}, results[0]['upgraded'])

    def test_upgrade_preflight_exception_always_notifies(self):
        internet = Mock()
        internet.is_available.side_effect = RuntimeError('preflight failed')
        worker = UpgradeSelected(Mock(), internet, {'operation.unexpected_error': 'Error'}, None)
        results = []
        worker.signal_finished.connect(results.append)
        worker.run()
        self.assertEqual(results, [{'success': False, 'updated': 0, 'types': set(), 'id': None, 'cancelled': False}])
        self.assertEqual((), worker._targets)

    def test_tray_reaps_both_closed_windows_without_another_click(self):
        app = QApplication.instance() or QApplication([])
        config = CoreConfigManager().get_default_config()
        with subprocess.Popen([sys.executable, '-c', 'pass']) as manage, \
                subprocess.Popen([sys.executable, '-c', 'pass']) as settings, \
                patch('dylathleen.view.qt.systray.UpdateCheck.start'), \
                patch('dylathleen.view.qt.systray.AppUpdateCheck.start'):
            tray = TrayIcon(config, QSize(800, 600), Mock(), manage, settings)
            deadline = time.monotonic() + 3
            while (tray.manage_process or tray.settings_process) and time.monotonic() < deadline:
                QTest.qWait(20)
            self.assertIsNone(tray.manage_process)
            self.assertIsNone(tray.settings_process)
            for child in (manage, settings):
                with self.assertRaises(ChildProcessError):
                    os.waitpid(child.pid, os.WNOHANG)
            tray.child_timer.stop()
            tray.deleteLater()
            app.processEvents()

    def test_tray_keeps_tracking_the_restarted_window_until_close(self):
        app = QApplication.instance() or QApplication([])
        config = CoreConfigManager().get_default_config()
        script = """
import os, sys
from dylathleen.view.util.util import relaunch
sys.argv = ['-c', 'import os; print(os.getpid(), flush=True); input()']
os.environ.pop('APPIMAGE', None)
relaunch()
"""
        with subprocess.Popen([sys.executable, '-c', script], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              text=True) as child, patch('dylathleen.view.qt.systray.UpdateCheck.start'), \
                patch('dylathleen.view.qt.systray.AppUpdateCheck.start'), \
                patch('dylathleen.view.qt.systray.Popen') as launch:
            tray = TrayIcon(config, QSize(800, 600), Mock(), child)
            try:
                self.assertEqual(str(child.pid), child.stdout.readline().strip())
                for _ in range(3):
                    tray.show_manage_window()
                launch.assert_not_called()
            finally:
                child.communicate('\n', timeout=5)
                tray.child_timer.stop()
                tray.deleteLater()
            tray.show_manage_window()
            launch.assert_called_once()
            app.processEvents()
