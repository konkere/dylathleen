from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QFont, QFontDatabase, QFontInfo
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QPushButton, QComboBox, QLineEdit, QSpinBox, QLabel, QStyle, QStyleOptionSpinBox

from dylathleen.view.qt.font_picker import FontPicker
from dylathleen.gems.flatpak.model import FlatpakApplication
from dylathleen.view.qt.package_table_model import PackageColumn
from dylathleen.view.qt.settings import SettingsPage, LeaveSettingsDialog, SettingsWindow
from dylathleen.view.qt.settings_form import Switch
from dylathleen.view.util.translation import get_available_keys, get_locale_keys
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
        self.addCleanup(lambda: w.current_page.cancel() if isinstance(w.current_page, SettingsPage) else w.leave_page())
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
        with patch('dylathleen.view.qt.settings.LeaveSettingsDialog.exec_', return_value=False) as ask:
            self.assertFalse(self.window.leave_page())
            ask.assert_called_once()
        p.cancel()
        self.assertIsNone(self.window.current_page)
        self.assertEqual(font.pointSize(), self.qt.font().pointSize())
        self.assertEqual('workspace-light', self.data['ui']['theme'])

    def test_harbor_fits_general_page_and_cancel_keeps_storage(self):
        from dylathleen.context import set_theme
        from dylathleen.view.qt.workspace_style import apply_workspace_style
        self.addCleanup(self.qt.setStyleSheet, self.qt.styleSheet())
        self.addCleanup(self.qt.setPalette, self.qt.palette())
        self.addCleanup(self.qt.setFont, self.qt.font())
        self.qt.setFont(QFont('DejaVu Sans', 9))
        set_theme('workspace-light', self.qt, self.window.logger)
        apply_workspace_style(self.window, 'workspace-light')
        self.window.resize(820, 550)
        page = self.open()
        QTest.qWait(80)
        area = page.forms['general']
        field = page.findChild(QLineEdit, 'harbor')
        self.assertTrue(field.isVisible())
        self.assertEqual(0, area.horizontalScrollBar().maximum())
        self.assertEqual(0, area.verticalScrollBar().maximum())
        target = Path.home() / 'cancelled'
        field.setText(str(target))
        self.assertTrue(area.changed())
        page.cancel()
        self.assertFalse(target.exists())
        self.assertIsNone(self.data.get('harbor'))

    def test_nonempty_previous_harbor_is_information_after_success(self):
        from dylathleen.api.abstract.view import MessageType
        from dylathleen.commons.icon_choices import IconChoices
        from tests.common.test_icon_choices import image
        store = IconChoices()
        store.save('demo', image(), 'file', 'old')
        old = store.directory
        (old / '.untouched').write_text('mine')
        page = self.open()
        target = Path.home() / 'New Harbor'
        page.findChild(QLineEdit, 'harbor').setText(str(target))
        with patch('dylathleen.session.ipc.wake'), patch.object(self.window.manager, 'managers', []), patch(
                'dylathleen.view.qt.settings.dialog.show_message') as shown:
            page.save()
            self.assertTrue(page.thread_save_settings.wait(3000))
            QTest.qWait(50)
            shown.assert_called_once()
            self.assertEqual(MessageType.INFO, shown.call_args.kwargs['type_'])
            self.assertIn(str(old), shown.call_args.kwargs['body'])
            self.assertNotIn(page.i18n['settings.error'], shown.call_args.kwargs['body'])
            self.assertEqual(str(target), self.data['harbor'])
            self.assertEqual('mine', (old / '.untouched').read_text())
            self.assertIsNone(self.window.current_page)

    def test_harbor_only_moves_on_save(self):
        page = self.open()
        field = page.findChild(QLineEdit, 'harbor')
        self.assertEqual(str(Path.home() / '.dylathleen'), field.text())
        target = Path.home() / 'New Harbor'
        field.setText(str(target))
        self.assertFalse(target.exists())
        with patch('dylathleen.session.ipc.wake') as wake, patch.object(self.window.manager, 'managers', []):
            page.save()
            self.assertTrue(page.thread_save_settings.wait(3000))
            QTest.qWait(50)
            wake.assert_called_once_with('--reload')
            self.assertEqual(str(target), self.data['harbor'])
            self.assertTrue((target / 'icons').is_dir())
            self.window.show_settings()
            self.assertEqual(str(target), self.window.current_page.findChild(QLineEdit, 'harbor').text())

    def test_validation_save_and_reopen(self):
        p = self.open()
        p.findChild(QSpinBox, 'updates_interval').setValue(2)
        with patch.object(p, '_error') as error:
            p.save()
            error.assert_called_once()
        p.findChild(QSpinBox, 'updates_interval').setValue(60)
        p.findChild(Switch, 'sys_notify').click()
        p.findChild(QComboBox, 'theme').setCurrentIndex(1)
        with patch('dylathleen.view.qt.settings.ConfirmationDialog.ask', return_value=False) as restart, \
                patch('dylathleen.view.qt.settings.dialog.show_message') as error, \
                patch.object(self.window.manager, 'managers', []):
            p.save()
            self.assertFalse(self.window.leave_page())
            self.assertTrue(p.thread_save_settings.wait(3000))
            QTest.qWait(40)
            error.assert_not_called()
            restart.assert_not_called()
            self.assertIsNone(self.window.current_page)
            self.assertFalse(self.data['system']['notifications'])
            self.window.show_settings()
            reopened = self.window.current_page
            self.assertEqual(1, reopened.findChild(QComboBox, 'theme').currentIndex())
            self.assertFalse(reopened.findChild(Switch, 'sys_notify').isChecked())

    def test_session_choices_survive_save_without_changing_notifications_or_interval(self):
        page = self.open()
        self.assertEqual('legacy', page.findChild(QComboBox, 'session_updates').currentData())
        page.findChild(Switch, 'session_icons').click()
        page.findChild(Switch, 'session_tray').click()
        page.findChild(QComboBox, 'session_updates').setCurrentIndex(2)
        with patch('dylathleen.session.ipc.wake') as wake, patch.object(self.window.manager, 'managers', []):
            page.save()
            self.assertTrue(page.thread_save_settings.wait(3000))
            QTest.qWait(50)
            wake.assert_called_once_with('--reload')
            self.assertEqual(dict(icons=False, tray=True, updates=False), self.data['background'])
            self.assertEqual(60, self.data['updates']['periodic_interval'])
            self.assertTrue(self.data['system']['notifications'])
            self.window.show_settings()
            reopened = self.window.current_page
            self.assertIs(False, reopened.findChild(QComboBox, 'session_updates').currentData())
            self.assertTrue(reopened.findChild(Switch, 'session_tray').isChecked())
            self.assertFalse(reopened.findChild(Switch, 'session_icons').isChecked())

    def test_font_family_style_and_size_apply_to_live_widgets_and_survive_save(self):
        w = self.window
        self.refresh_installed([FlatpakApplication(id='org.app', name='Application', installed=True,
                                                   version='1', update=True)])
        inspector = self.full_view()
        w.table_apps.selectRow(0)
        p = self.open()
        original = self.qt.font()
        original_button_size = QFontInfo(w.view_button.font()).pixelSize()
        self.addCleanup(self.qt.setFont, original)
        p.nav.setCurrentRow(1)
        family = p.findChild(FontPicker, 'family')
        styles = p.findChild(QComboBox, 'font_style')
        candidate = next((name, style) for name in ('DejaVu Sans', 'Liberation Sans', 'Ubuntu')
                         for style in QFontDatabase().styles(name) if style in ('Italic', 'Oblique'))
        family.setCurrentIndex(family.findData(candidate[0]))
        styles.setCurrentIndex(styles.findData(candidate[1]))
        p.findChild(QSpinBox, 'size').setValue(16)
        QTest.qWait(20)
        version = w.table_apps.indexWidget(w.table_apps.model().index(0, PackageColumn.VERSION))
        widgets = [w.table_apps, w.table_apps.horizontalHeader(), w.view_button, p.search,
                   w.type_navigator, w.check_apps, w.label_status, w.input_name.findChild(QLineEdit),
                   version.findChild(QLabel, 'app_version')]
        widgets.extend(label for label in inspector.findChildren(QLabel) if label.property('detail') in ('title', 'caption'))
        for widget in widgets:
            info = QFontInfo(widget.font())
            self.assertEqual(candidate[0], info.family(), widget.objectName())
            self.assertTrue(info.italic(), widget.objectName())
        self.assertEqual(16, p.search.font().pointSize())
        self.assertGreater(QFontInfo(w.view_button.font()).pixelSize(), original_button_size)
        with patch('dylathleen.view.qt.settings.ConfirmationDialog.ask') as restart, \
                patch.object(w.manager, 'managers', []):
            p.save()
            self.assertTrue(p.thread_save_settings.wait(3000))
            QTest.qWait(30)
            restart.assert_not_called()
        self.assertEqual((candidate[0], candidate[1], 16), tuple(self.data['ui'][key]
                         for key in ('font_family', 'font_style', 'font_size')))
        self.assertTrue(w.table_apps.isVisible())
        self.assertEqual(candidate[0], QFontInfo(w.table_apps.font()).family())

    def test_restart_prompts_only_for_locale_or_qt_startup_scaling(self):
        p = self.open()
        after = deepcopy(self.data)
        after['ui'].update(theme='workspace-dark', font_family='Ubuntu', font_style='Bold', font_size=16)
        after['system']['notifications'] = not after['system']['notifications']
        after['download']['icons'] = not after['download']['icons']
        after['memory_cache'].update(data_expiration=300, icon_expiration=120)
        after['boot']['load_apps'] = not after['boot']['load_apps']
        self.assertEqual((), p.restart_fields(self.data, after))
        after['locale'] = 'ru'
        after['ui']['scale_factor'] = 1.5
        self.assertEqual(('locale', 'scale_factor'), p.restart_fields(self.data, after))

    def test_unreviewed_languages_are_marked_without_changing_their_codes(self):
        page = self.open()
        chooser = page.findChild(QComboBox, 'locale')
        self.assertEqual('en', chooser.currentData())
        for key in get_available_keys():
            with self.subTest(language=key):
                index = chooser.findData(key)
                self.assertGreaterEqual(index, 0)
                name = page.i18n[f'locale.{key}'].capitalize()
                self.assertEqual(name if key in ('en', 'ru') else name + ' (unreviewed)',
                                 chooser.itemText(index))
        chooser.setCurrentIndex(chooser.findData('ca'))
        self.assertEqual('ca', chooser.currentData())

    def test_languages_and_font_search(self):
        self.assertEqual(set('ca de en es fr it pt ru tr zh'.split()), get_available_keys())
        families = ['Family ' + str(i) for i in range(500)] + ['Ubuntu', 'Long' * 100]
        with patch('dylathleen.view.qt.font_picker.QFontDatabase') as fonts:
            fonts.return_value.families.return_value = families
            p = self.open()
        p.nav.setCurrentRow(1)
        picker = p.findChild(FontPicker)
        initial = picker.currentData()
        self.assertEqual('Search fonts', picker.query.placeholderText())
        QTest.keyClick(picker, Qt.Key_F)
        self.assertEqual('f', picker.query.text())
        self.assertEqual(initial, picker.currentData())
        picker.query.clear()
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

    def test_leave_routes_preserve_draft_then_discard(self):
        p = self.open()
        original = self.qt.font().pointSize()
        p.findChild(QSpinBox, 'size').setValue(14)
        w = self.window
        with patch.object(LeaveSettingsDialog, 'exec_', return_value=LeaveSettingsDialog.Rejected) as ask:
            for leave in (w._open_applications, w.show_backend_actions, lambda: QTest.keyClick(p, Qt.Key_Escape),
                          w.close):
                ask.reset_mock()
                leave()
                ask.assert_called_once()
                self.assertIs(p, w.current_page)
                self.assertEqual(14, self.qt.font().pointSize())
        with patch.object(LeaveSettingsDialog, 'exec_', return_value=LeaveSettingsDialog.DISCARD):
            w.show_backend_actions()
        self.assertEqual('backend_actions', w.current_page.objectName())
        self.assertEqual(original, self.qt.font().pointSize())

    def test_save_before_navigation_requires_success(self):
        p = self.open()
        w = self.window
        interval = p.findChild(QSpinBox, 'updates_interval')
        interval.setValue(2)
        with patch.object(LeaveSettingsDialog, 'exec_', return_value=LeaveSettingsDialog.Accepted), \
                patch('dylathleen.view.qt.settings.ConfirmationDialog.ask', return_value=False), \
                patch.object(p, '_error') as error, patch.object(w.manager, 'managers', []):
            w.show_backend_actions()
            error.assert_called_once()
            self.assertIs(p, w.current_page)
            interval.setValue(90)
            with patch.object(p.thread_save_settings.view, 'save', return_value=(False, ['failed'])):
                w.close()
                self.assertTrue(p.thread_save_settings.wait(3000))
                QTest.qWait(50)
            error.assert_called_with(['failed'])
            self.assertTrue(p.isEnabled())
            self.assertEqual(90, interval.value())
            interval.setValue(60)
            p.findChild(Switch, 'sys_notify').click()
            w.show_backend_actions()
            self.assertIs(p, w.current_page)
            self.assertTrue(p.thread_save_settings.wait(3000))
            QTest.qWait(50)
            self.assertTrue(w.isVisible())
            self.assertEqual('backend_actions', w.current_page.objectName())

    def test_save_before_closing_main_and_standalone(self):
        p = self.open()
        w = self.window
        with patch.object(LeaveSettingsDialog, 'exec_', return_value=LeaveSettingsDialog.Accepted), \
                patch('dylathleen.view.qt.settings.ConfirmationDialog.ask', return_value=False), \
                patch.object(w.manager, 'managers', []):
            for host in (w, SettingsWindow(w.manager, w.i18n)):
                host.show()
                page = p if host is w else host.page
                page.findChild(Switch, 'sys_notify').click()
                self.assertFalse(host.close())
                self.assertTrue(page.thread_save_settings.wait(3000))
                QTest.qWait(60)
                self.assertFalse(host.isVisible())

    def test_exit_dialog_wording_order_and_escape(self):
        dialog = LeaveSettingsDialog(self.window, get_locale_keys('ru')[1])
        dialog.show()
        self.assertEqual('Выход из настроек', dialog.windowTitle())
        self.assertEqual('Есть несохранённые изменения.', dialog.findChild(QLabel).text())
        buttons = sorted(dialog.findChildren(QPushButton), key=lambda b: b.x())
        self.assertEqual(['Не сохранять', 'Остаться', 'Сохранить'], [b.text() for b in buttons])
        for button, expected in zip(buttons, (dialog.DISCARD, dialog.Rejected, dialog.Accepted)):
            dialog.show()
            button.click()
            self.assertEqual(expected, dialog.result())
        dialog.show()
        QTest.keyClick(dialog, Qt.Key_Escape)
        self.assertEqual(dialog.Rejected, dialog.result())

    def test_exit_button_ink_is_vertically_centred(self):
        dialog = LeaveSettingsDialog(self.window, get_locale_keys('ru')[1])
        self.addCleanup(dialog.close)
        for button in dialog.findChildren(QPushButton):
            button.setFont(QFont('DejaVu Sans', 14))
        dialog.show()
        self.qt.processEvents()
        for button in dialog.findChildren(QPushButton):
            # Compare the same button with and without its caption to exclude the focus ring.
            label = button.text()
            button.setFixedSize(button.size())
            painted = button.grab().toImage()
            button.setText('')
            blank = button.grab().toImage()
            button.setText(label)
            rows = [y for y in range(painted.height())
                    if any(painted.pixel(x, y) != blank.pixel(x, y) for x in range(painted.width()))]
            self.assertTrue(rows, label)
            top, bottom = rows[0], painted.height() - 1 - rows[-1]
            self.assertLessEqual(abs(top - bottom), painted.devicePixelRatio(), label)
