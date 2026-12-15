from copy import deepcopy
from unittest.mock import patch

from PyQt5.QtCore import Qt
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QComboBox, QSpinBox, QLabel, QStyle, QStyleOptionSpinBox

from dylathleen.view.qt.font_picker import FontPicker
from dylathleen.view.qt.settings import SettingsPage
from dylathleen.view.qt.settings_form import Switch
from dylathleen.view.util.translation import get_available_keys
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

    def test_languages_and_font_search(self):
        self.assertEqual(set('ca de en es fr it pt ru tr zh'.split()), get_available_keys())
        families = ['Family ' + str(i) for i in range(500)] + ['Ubuntu', 'Long' * 100]
        with patch('dylathleen.view.qt.font_picker.QFontDatabase') as fonts:
            fonts.return_value.families.return_value = families
            p = self.open()
        p.nav.setCurrentRow(1)
        picker = p.findChild(FontPicker)
        initial = picker.currentData()
        picker.showPopup()
        self.qt.processEvents()
        self.assertTrue(picker.screen().availableGeometry().contains(picker.popup.geometry()))
        self.assertTrue(picker.results.verticalScrollBar().isVisible())
        self.assertGreater(picker.results.verticalScrollBar().maximum(), 0)
        self.assertEqual(families[-1], picker.proxy.index(502, 0).data(Qt.ToolTipRole))
        picker.query.setText('missing')
        QTest.keyClick(picker.query, Qt.Key_Return)
        self.assertEqual(initial, picker.currentData())
        picker.query.setText('BuN')
        self.assertEqual(1, picker.proxy.rowCount())
        self.assertEqual(initial, picker.currentData())
        QTest.keyClick(picker.query, Qt.Key_Return)
        self.assertEqual('Ubuntu', p.appearance['font_family'])
        picker.showPopup()
        QTest.keyClick(picker.query, Qt.Key_Up)
        QTest.keyClick(picker.query, Qt.Key_Escape)
        self.assertFalse(picker.popup.isVisible())
        self.assertEqual('Ubuntu', picker.currentData())
        picker.showPopup()
        picker.results.setCurrentIndex(picker.proxy.index(0, 0))
        QTest.keyClick(picker.query, Qt.Key_Return)
        self.assertIsNone(p.appearance['font_family'])

    def test_numeric_edit_and_switch_states(self):
        page = self.open()
        page.nav.setCurrentRow(1)
        self.qt.processEvents()
        spin = page.findChild(QSpinBox, 'table_max')
        self.assertIn('rows', [label.text() for label in spin.parent().findChildren(QLabel)])
        spin.selectAll()
        self.assertEqual(str(spin.value()), spin.lineEdit().selectedText())
        self.qt.clipboard().setText('71')
        QTest.keyClick(spin, Qt.Key_V, Qt.ControlModifier)
        QTest.keyClick(spin, Qt.Key_Return)
        self.assertEqual(71, spin.value())
        option = QStyleOptionSpinBox()
        spin.initStyleOption(option)
        for control, expected in ((QStyle.SC_SpinBoxUp, 72), (QStyle.SC_SpinBoxDown, 71)):
            rect = spin.style().subControlRect(QStyle.CC_SpinBox, option, control, spin)
            QTest.mouseClick(spin, Qt.LeftButton, pos=rect.center())
            self.assertEqual(expected, spin.value())
        switch = page.findChild(Switch, 'hdpi')
        switch.setFocus()
        before = switch.grab().toImage()
        QTest.keyClick(switch, Qt.Key_Space)
        self.assertNotEqual(before, switch.grab().toImage())
        state = switch.isChecked()
        switch.setDisabled(True)
        QTest.mouseClick(switch, Qt.LeftButton)
        self.assertEqual(state, switch.isChecked())
