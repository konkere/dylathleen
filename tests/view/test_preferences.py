from copy import deepcopy
from unittest.mock import patch

from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QComboBox, QSpinBox

from dylathleen.view.qt.settings import SettingsPage
from dylathleen.view.qt.settings_form import Switch
from tests.view.package_window import PackageWindowTest


class PreferencesTest(PackageWindowTest):
    def open(self):
        w = self.window
        self.data = deepcopy(w.config)
        config = w.manager.configman
        for stub in (patch.object(config, 'get_config', side_effect=lambda: deepcopy(self.data)),
                     patch.object(config, 'save_config', side_effect=self.data.update),
                     patch('dylathleen.view.core.settings.system_minutes', return_value=60)):
            stub.start()
            self.addCleanup(stub.stop)
        with patch.object(w.manager, 'managers', []):
            w.show_settings()
        self.assertIsInstance(w.current_page, SettingsPage)
        self.addCleanup(lambda: w.current_page and w.current_page.cancel())
        return w.current_page

    def test_preview_cancel_and_guard(self):
        p = self.open()
        self.assertEqual(6, p.nav.count())
        self.assertFalse(self.window.workspace.isVisible())
        font = self.qt.font()
        self.addCleanup(self.qt.setFont, font)
        p.nav.setCurrentRow(1)
        p.findChild(QComboBox, 'theme').setCurrentIndex(2)
        p.findChild(QSpinBox, 'size').setValue(14)
        self.assertEqual(14, self.qt.font().pointSize())
        with patch('dylathleen.view.qt.settings.ConfirmationDialog.ask', return_value=False) as ask:
            self.assertFalse(self.window.leave_page())
            ask.assert_called_once()
        p.cancel()
        self.assertIsNone(self.window.current_page)
        self.assertEqual(font.pointSize(), self.qt.font().pointSize())
        self.assertEqual('workspace-light', self.data['ui']['theme'])

    def test_validation_save_and_reopen(self):
        p = self.open()
        p.findChild(QSpinBox, 'updates_interval').setValue(2)
        with patch.object(p, '_error') as error:
            p.save()
            error.assert_called_once()
        p.findChild(QSpinBox, 'updates_interval').setValue(60)
        p.findChild(Switch, 'sys_notify').click()
        p.findChild(QComboBox, 'theme').setCurrentIndex(1)
        with patch('dylathleen.view.qt.settings.ConfirmationDialog.ask', return_value=False), \
                patch('dylathleen.view.qt.settings.dialog.show_message') as error, \
                patch.object(self.window.manager, 'managers', []):
            p.save()
            self.assertFalse(self.window.leave_page())
            self.assertTrue(p.thread_save_settings.wait(3000))
            QTest.qWait(40)
            error.assert_not_called()
            self.assertIsNone(self.window.current_page)
            self.assertFalse(self.data['system']['notifications'])
            self.window.show_settings()
            reopened = self.window.current_page
            self.assertEqual(1, reopened.findChild(QComboBox, 'theme').currentIndex())
            self.assertFalse(reopened.findChild(Switch, 'sys_notify').isChecked())
