from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from PyQt5.QtCore import QPoint, Qt
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QDialogButtonBox, QFileDialog, QPushButton

from dylathleen.context import apply_style_sheet, set_theme
from dylathleen.gems.flatpak.model import FlatpakApplication
from dylathleen.stylesheet import WORKSPACE_PALETTES
from dylathleen.view.qt.dialog import ConfirmationDialog
from dylathleen.view.qt.info import InfoDialog
from dylathleen.view.qt.qt_utils import window_settings
from dylathleen.view.qt.root import RootDialog
from dylathleen.view.qt.settings import LeaveSettingsDialog
from dylathleen.view.qt.upgrade_preview import UpgradeConfirmation
from dylathleen.view.qt.view_model import PackageView
from dylathleen.view.qt.workspace_style import apply_workspace_style
from dylathleen.view.util.translation import I18n, get_locale_keys
from tests.view.package_window import PackageWindowTest


class DialogActionsTest(PackageWindowTest):
    def setUp(self):
        super().setUp()
        self.addCleanup(self.qt.setPalette, self.qt.palette())
        self.addCleanup(apply_style_sheet, self.qt, self.qt.styleSheet())
        self.tr = I18n(*get_locale_keys('ru'), *get_locale_keys('en'))

    def assert_button_order(self, widget, *buttons):
        self.qt.processEvents()
        rects = [button.rect().translated(button.mapTo(widget, QPoint())) for button in buttons]
        for button, rect in zip(buttons, rects):
            self.assertTrue(button.isVisible())
            self.assertTrue(widget.rect().contains(rect), (widget.size(), button.text(), rect))
        for left, right in zip(rects, rects[1:]):
            self.assertLess(left.right(), right.left(), [button.text() for button in buttons])
            self.assertLessEqual(abs(left.center().y() - right.center().y()), 1)

    def test_modal_confirmation_and_password_buttons(self):
        tr = self.tr
        for theme in WORKSPACE_PALETTES:
            with self.subTest(theme=theme):
                set_theme(theme, self.qt, self.window.logger)
                prompt = ConfirmationDialog(tr['settings'], tr['prefs.restart'], tr)
                self.addCleanup(prompt.close)
                prompt.show()
                cancel = prompt.findChild(QPushButton, 'bt_cancel')
                accept = prompt.findChild(QPushButton, 'ok')
                self.assert_button_order(prompt, cancel, accept)
                self.assertTrue(accept.isDefault())
                QTest.keyClick(prompt, Qt.Key_Escape)
                self.assertFalse(prompt.confirmed)
                prompt.show()
                QTest.keyClick(prompt, Qt.Key_Return)
                self.assertTrue(prompt.confirmed)

                scope = ConfirmationDialog('Flatpak', tr['flatpak.install.install_level.body'].format('Test'), tr,
                                           confirmation_label=tr['no'], deny_label=tr['yes'],
                                           reverse_button_order=True)
                self.addCleanup(scope.close)
                scope.show()
                no = scope.findChild(QPushButton, 'ok')
                yes = scope.findChild(QPushButton, 'bt_cancel')
                self.assert_button_order(scope, no, yes)
                yes.click()
                self.assertFalse(scope.confirmed)
                scope.show()
                QTest.keyClick(scope, Qt.Key_Return)
                self.assertTrue(scope.confirmed)

                password = RootDialog(tr)
                self.addCleanup(password.close)
                password.show()
                self.assert_button_order(password, password.bt_cancel, password.bt_ok)
                self.assertTrue(password.bt_ok.isDefault())
                QTest.keyClick(password, Qt.Key_Escape)
                self.assertFalse(password.valid)

    def test_confirmed_language_and_scale_changes_request_in_place_restart(self):
        self.refresh_installed([])
        for key in ('locale', 'scale_factor', 'auto_scale', 'hdpi'):
            self.window.show_settings()
            page = self.window.current_page
            before = page.saved_config
            config = deepcopy(before)
            if key == 'locale':
                config[key] = 'ru' if before[key] != 'ru' else 'en'
            elif key == 'scale_factor':
                config['ui'][key] += .25
            else:
                config['ui'][key] = not before['ui'][key]
            page.thread_save_settings.result = (True, [])
            with (self.subTest(key=key), patch.object(ConfirmationDialog, 'ask', return_value=True),
                  patch.object(page.manager.configman, 'get_config', return_value=config),
                  patch('dylathleen.view.qt.settings.util.restart_app') as restart):
                page._settings_saved()
                restart.assert_called_once_with()
                self.assertIsNone(self.window.current_page)

    def test_inline_pages_and_alternative_actions(self):
        w = self.window
        self.refresh_installed([])
        for theme in WORKSPACE_PALETTES:
            with self.subTest(theme=theme):
                w.config['ui']['theme'] = theme
                set_theme(theme, self.qt, w.logger)
                apply_workspace_style(w, theme)
                w.show_settings()
                page = w.current_page
                self.assert_button_order(page, page.findChild(QPushButton, 'cancel'), page.findChild(QPushButton, 'ok'))
                leave = LeaveSettingsDialog(page, self.tr)
                self.addCleanup(leave.close)
                leave.show()
                by_label = {button.text(): button for button in leave.findChildren(QPushButton)}
                self.assert_button_order(leave, *(by_label[self.tr[f'prefs.{key}']] for key in ('discard', 'stay', 'save')))
                self.assertTrue(by_label[self.tr['prefs.stay']].isDefault())
                QTest.keyClick(leave, Qt.Key_Return)
                self.assertEqual(leave.Rejected, leave.result())
                seen = []

                def answer_restart(prompt):
                    prompt.show()
                    cancel = prompt.findChild(QPushButton, 'bt_cancel')
                    accept = prompt.findChild(QPushButton, 'ok')
                    self.assert_button_order(prompt, cancel, accept)
                    cancel.click()
                    seen.append(prompt.windowTitle())
                    return prompt.confirmed

                page.thread_save_settings.result = (True, [])
                config = deepcopy(page.saved_config)
                config['ui']['scale_factor'] += .25
                with patch.object(ConfirmationDialog, 'ask', autospec=True, side_effect=answer_restart), \
                        patch.object(page.manager.configman, 'get_config', return_value=config), \
                        patch('dylathleen.view.qt.settings.util.restart_app') as restart:
                    page._settings_saved()
                    restart.assert_not_called()
                self.assertEqual([w.i18n['settings']], seen)
                self.assertIsNone(w.current_page)

                upgrade = UpgradeConfirmation(dict(title='Test', confirmation_label=None, deny_label=None),
                                              None, [], self.tr)
                self.addCleanup(upgrade.close)
                upgrade.show()
                accept = upgrade.findChild(QPushButton, 'ok')
                cancel = upgrade.findChild(QPushButton, 'bt_cancel')
                self.assert_button_order(upgrade, cancel, accept)
                self.assertIs(upgrade.focusProxy(), cancel)
                answers = []
                upgrade.answered.connect(answers.append)
                cancel.click()
                accept.click()
                self.assertEqual([False, True], answers)
                upgrade.close()

                pkg = PackageView(FlatpakApplication(name='Test'), self.tr)
                info = InfoDialog({'__app__': pkg}, None, self.tr, True)
                self.addCleanup(info.close)
                info.show()
                info._show_full_field_val('Detail')
                self.assert_button_order(info, info.bt_back, info.bt_close, info.bt_copy_close)
                info.close()

    def test_file_chooser_orders_cancel_before_open_or_choose(self):
        for theme in WORKSPACE_PALETTES:
            set_theme(theme, self.qt, self.window.logger)
            for mode in (QFileDialog.ExistingFile, QFileDialog.Directory):
                with self.subTest(theme=theme, mode=mode):
                    directory = str(Path(window_settings().fileName()).parent)
                    chooser = QFileDialog(directory=directory, options=QFileDialog.DontUseNativeDialog)
                    self.addCleanup(chooser.close)
                    chooser.setFileMode(mode)
                    chooser.show()
                    buttons = chooser.findChild(QDialogButtonBox)
                    cancel = buttons.button(QDialogButtonBox.Cancel)
                    accept, = (button for button in buttons.buttons()
                               if buttons.buttonRole(button) == QDialogButtonBox.AcceptRole)
                    self.assert_button_order(chooser, cancel, accept)
                    cancel.click()
                    self.assertEqual(chooser.Rejected, chooser.result())
