import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from PyQt5.QtCore import QSize
from PyQt5.QtWidgets import QApplication, QCheckBox, QComboBox, QLineEdit, QPlainTextEdit, QPushButton, QScrollArea

from dylathleen.commons.command_launcher import LauncherStore
from dylathleen.daemon.client import AuthorizationDenied
from dylathleen.gems.appimage.launchers import AppImageTarget
from dylathleen.gems.flatpak import controller
from dylathleen.commons.launcher_settings import LauncherSettings
from dylathleen.gems.flatpak.launchers import FlatpakTarget
from dylathleen.gems.flatpak.model import FlatpakApplication
from dylathleen.view.qt.components import to_widget
from dylathleen.view.qt.dialog import ConfirmationDialog
from dylathleen.view.util.translation import I18n, get_locale_keys
from tests.qt import QtTestCase


class FlatpakLauncherDialogTest(QtTestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication(['test', '-platform', 'offscreen'])

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name)
        self.package = FlatpakApplication(id='org.gnome.gedit', name='gedit', arch='x86_64', branch='stable',
                                         installation='user', installed=True, ref='app/org.gnome.gedit/x86_64/stable')
        self.target = FlatpakTarget.for_package(self.package)
        self.english = self.translations('en')
        self.settings = self.new_settings(self.english)

    def translations(self, locale):
        return I18n(*get_locale_keys(locale), *get_locale_keys('en'))

    def new_settings(self, i18n):
        settings = LauncherSettings(i18n)
        settings.stores = {name: LauncherStore(self.path / name, os.geteuid(), self.path)
                           for name in ('user', 'system')}
        return settings

    def dialog(self, title, body, components, i18n, work_area, **kwargs):
        widgets = [to_widget(component, i18n) for component in components]
        with patch('dylathleen.view.qt.qt_utils.dialog_work_area', return_value=work_area):
            dialog = ConfirmationDialog(title, body, i18n, widgets=widgets, **kwargs)
        self.addCleanup(dialog.close)
        dialog.show()
        self.qt.processEvents()
        work = dialog.size()
        self.assertLessEqual(work.height(), work_area.height())
        self.assertLessEqual(work.width(), work_area.width())
        scroll = dialog.findChild(QScrollArea)
        details = (title, body, work, scroll.widget().size(), scroll.viewport().size(),
                   [type(component).__name__ for component in components])
        self.assertEqual(scroll.horizontalScrollBar().maximum(), 0, details)
        self.assertEqual(scroll.verticalScrollBar().maximum(), 0, details)
        for button in dialog.findChildren(QPushButton):
            self.assertTrue(button.isVisible())
        return dialog

    def test_create_and_preview_localization_and_geometry(self):
        for locale, width, height, point_size in (('en', 800, 600, 10), ('ru', 640, 480, 12)):
            with self.subTest(locale=locale, width=width):
                settings = self.new_settings(self.translations(locale))
                user_bin = settings.stores['user'].path
                name = 'gedit-test-' + locale
                i18n, seen = settings.i18n, []
                original_font = self.qt.font()
                font = self.qt.font()
                font.setPointSize(point_size)
                self.qt.setFont(font)
                try:
                    def interact(title, body, components, **kwargs):
                        dialog = self.dialog(title, body, components, i18n, QSize(width, height), **kwargs)
                        seen.append(title)
                        if dialog.findChild(QCheckBox):
                            box = dialog.findChild(QCheckBox)
                            self.assertEqual(box.text(), settings.label('ssh'))
                            self.assertFalse(box.isChecked())
                            self.assertEqual(body, settings.label('warning.flatpak'))
                            field = dialog.findChild(QLineEdit, 'launcher_name')
                            self.assertTrue(field.text())
                            field.setText(name)
                            box.setChecked(True)
                        else:
                            path = dialog.findChild(QLineEdit).text()
                            script = dialog.findChild(QPlainTextEdit).toPlainText()
                            self.assertEqual(path, str(user_bin / name))
                            self.assertEqual(script, self.target.script(True))
                            self.assertIn(settings.label('path_visible'), components[-1].value)
                        dialog.close()
                        return True

                    watcher = Mock(request_confirmation=interact)
                    with patch('dylathleen.commons.launcher_settings.desktop_path', return_value=(user_bin,)):
                        self.assertTrue(settings.configure(self.target, watcher), watcher.show_message.call_args)
                    self.assertEqual(len(seen), 2)
                    self.assertEqual((user_bin / name).read_text(), self.target.script(True))
                    watcher.show_message.assert_not_called()
                    # Keep each locale's create flow independent.
                    (user_bin / name).unlink()
                finally:
                    self.qt.setFont(original_font)

    def test_system_selection_and_denial_leave_files_untouched(self):
        def interact(title, body, components, **kwargs):
            if kwargs['confirmation_label'] == self.settings.label('preview'):
                form = components[0]
                scope = form.components[1]
                scope.value = scope.options[1]
                form.components[0].set_value('gedit-test')
            elif kwargs['confirmation_label'] == self.settings.label('save'):
                self.assertEqual(components[0].value, str(self.path / 'system/gedit-test'))
            return True
        watcher = Mock(request_confirmation=interact)
        with patch('dylathleen.daemon.client.change_launcher', side_effect=AuthorizationDenied('denied')) as api:
            self.assertFalse(self.settings.configure(self.target, watcher))
        api.assert_called_once_with('save', self.target, 'gedit-test', '', '', False)
        self.assertIn(self.settings.label('denied'), watcher.show_message.call_args.args[1])
        self.assertFalse((self.path / 'system').exists())

    def test_appimage_ssh_checkbox_defaults_off_and_preview_uses_only_environment(self):
        target = AppImageTarget('d' * 32, 'Demo Image')
        settings = self.new_settings(self.translations('ru'))

        def interact(title, body, components, **kwargs):
            dialog = self.dialog(title, body, components, settings.i18n, QSize(640, 480), **kwargs)
            box = dialog.findChild(QCheckBox)
            if box:
                self.assertFalse(box.isChecked())
                self.assertEqual(body, settings.label('warning.appimage'))
                box.setChecked(True)
            else:
                script = dialog.findChild(QPlainTextEdit).toPlainText()
                self.assertIn('GDK_BACKEND=x11 QT_QPA_PLATFORM=xcb', script)
                self.assertNotIn('--socket', script)
            dialog.close()
            return True

        watcher = Mock(request_confirmation=interact)
        self.assertTrue(settings.configure(target, watcher), watcher.show_message.call_args)
        saved, = settings.stores['user'].list(target.key, os.geteuid())
        self.assertTrue(saved.ssh)

    def test_edit_then_delete_through_existing_command_selector(self):
        store = self.settings.stores['user']
        store.save('gedit-test', self.target.key, os.geteuid(), True, self.target.script(True), protected=())
        delete = False

        def interact(title, body, components, **kwargs):
            action = kwargs['confirmation_label']
            if action == self.settings.label('continue'):
                selection = components[0].components[0]
                selection.value = selection.options[3 if delete else 2]
            elif action == self.settings.label('preview'):
                components[0].components[0].set_value('gedit-renamed')
                self.assertTrue(components[1].values)
            elif action == self.settings.label('remove'):
                self.assertEqual(components[1].value, self.target.script(True))
            return True
        watcher = Mock(request_confirmation=interact)
        self.assertTrue(self.settings.configure(self.target, watcher))
        self.assertFalse((store.path / 'gedit-test').exists())
        self.assertTrue((store.path / 'gedit-renamed').is_file())
        delete = True
        self.assertTrue(self.settings.configure(self.target, watcher))
        self.assertEqual(store.list(self.target.key, os.geteuid()), [])

    def test_existing_actions_fit_a_small_scaled_screen_with_a_long_name(self):
        settings = self.new_settings(self.translations('ru'))
        store = settings.stores['user']
        name = 'a' * 64
        store.save(name, self.target.key, os.geteuid(), True, self.target.script(True), protected=())
        original_font = self.qt.font()
        font = self.qt.font()
        font.setPointSize(12)
        self.qt.setFont(font)
        try:
            for index in (1, 2, 3):
                with self.subTest(action=index):
                    def interact(title, body, components, **kwargs):
                        dialog = self.dialog(title, body, components, settings.i18n, QSize(640, 480), **kwargs)
                        combo = dialog.findChild(QComboBox)
                        if combo:
                            combo.setCurrentIndex(index)
                            self.assertEqual(combo.currentData()[2].name, name)
                        elif index in (1, 3):
                            self.assertEqual(dialog.findChild(QLineEdit).text(), str(store.path / name))
                            self.assertEqual(dialog.findChild(QPlainTextEdit).toPlainText(), self.target.script(True))
                        else:
                            self.assertEqual(dialog.findChild(QLineEdit, 'launcher_name').text(), name)
                            self.assertTrue(dialog.findChild(QCheckBox).isChecked())
                        dialog.close()
                        return combo is not None
                    watcher = Mock(request_confirmation=interact)
                    self.assertFalse(settings.configure(self.target, watcher))
                    watcher.show_message.assert_not_called()
                    self.assertEqual((store.path / name).read_text(), self.target.script(True))
        finally:
            self.qt.setFont(original_font)

    def test_availability_in_distinct_paths_and_unknown_session(self):
        directory = self.settings.stores['user'].path
        path = directory / 'gedit-test'
        status = self.settings.path_status(path, (directory,), (self.path,))
        self.assertIn(self.settings.label('terminal_path').format(self.settings.label('path_visible')), status)
        self.assertIn(self.settings.label('desktop_path').format(self.settings.label('path_missing')), status)
        status = self.settings.path_status(path, (), None)
        self.assertIn(self.settings.label('path_unknown'), status)
        self.assertIn('command -v gedit-test', status)

    def test_menu_and_uninstall_only_cleanup_after_success(self):
        action, = self.package.get_custom_actions()
        self.assertEqual(action.manager_method, 'configure_launch')
        self.assertFalse(action.requires_root)
        self.assertEqual(FlatpakApplication(id='org.gnome.gedit', arch='x86_64', branch='stable').get_custom_actions(), [])
        manager = controller.FlatpakManager(Mock(i18n=self.english))
        manager._make_exports_dir = Mock(return_value=True)
        manager.revert_ignored_update = Mock()
        handler = Mock(side_effect=((False, ''), (True, '')))
        store = self.settings.stores['user']
        store.save('gedit-test', self.target.key, os.geteuid(), False, self.target.script(), protected=())
        watcher = Mock()
        with (patch.object(controller, 'LauncherSettings', return_value=self.settings),
              patch.object(controller.flatpak, 'get_version'), patch.object(controller.flatpak, 'uninstall'),
              patch.object(controller.transaction, 'run_user', return_value=None),
              patch.object(controller.transaction, 'run_cli', handler)):
            self.assertFalse(manager.uninstall(self.package, None, watcher, None).success)
            self.assertTrue((store.path / 'gedit-test').exists())
            self.assertTrue(manager.uninstall(self.package, None, watcher, None).success)
        self.assertFalse((store.path / 'gedit-test').exists())
