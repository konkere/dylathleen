from copy import deepcopy
from unittest.mock import patch

from PyQt5.QtCore import Qt
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QComboBox, QLineEdit, QPushButton

from dylathleen.api.abstract.controller import InventoryState, SearchResult
from dylathleen.gems.debget.controller import DebGetManager
from dylathleen.gems.debget.model import DebGetApplication
from dylathleen.gems.flatpak.model import FlatpakApplication
from dylathleen.view.qt.settings_form import Switch
from tests.view.package_window import PackageWindowTest


class BackendPreferencesTest(PackageWindowTest):
    def setUp(self):
        super().setUp()
        self.manager = self.window.manager
        self.data = deepcopy(self.window.config)
        self.deb = next(m for m in self.manager.managers if isinstance(m, DebGetManager))
        for stub in (patch.object(self.manager.configman, 'get_config', side_effect=lambda: deepcopy(self.data)),
                     patch.object(self.manager.configman, 'save_config', side_effect=self.data.update),
                     patch('dylathleen.view.core.settings.system_minutes', return_value=60),
                     patch.object(self.manager.context, 'root_user', False),
                     patch('dylathleen.view.qt.settings.ConfirmationDialog.ask', return_value=False)):
            stub.start()
            self.addCleanup(stub.stop)
        for man in self.manager.managers:
            stub = patch.object(man, 'can_work', return_value=(True, None))
            stub.start()
            self.addCleanup(stub.stop)
        self.addCleanup(lambda: self.window.current_page and self.window.current_page.cancel())

    def test_registered_views_and_manual_directory_input(self):
        self.window.show_settings()
        p = self.window.current_page
        p.nav.setCurrentRow(4)
        buttons = p.forms['backends'].findChildren(QPushButton)
        self.assertEqual(['Common settings', 'AppImage', 'bin', 'deb-get', 'Flatpak', 'Snap'],
                         [b.text() for b in buttons])
        for index, key in ((1, 'installation_dir'), (2, 'user'), (2, 'system')):
            buttons[index].click()
            form = p.stack.currentWidget()
            self.assertTrue(any(b.text() == 'Browse…' for b in form.findChildren(QPushButton)))
            form.findChild(QLineEdit, key).setText('/tmp/test folder')
            tab = next(t for t in p.thread_save_settings.view.component.tabs if
                       (t.id or '').startswith('backend.' + buttons[index].text().lower() + '.'))
            self.assertEqual('/tmp/test folder', tab.get_content().components[0].get_component(key).value)
            p.back()
            self.assertIs(p.stack.currentWidget(), p.forms['backends'])

    def test_unavailable_keeps_enabled_preference_and_reason(self):
        self.deb.can_work.return_value = (False, 'missing native client')
        self.window.show_settings()
        p = self.window.current_page
        switch = p.findChild(Switch, 'enable_debget')
        self.assertFalse(switch.isEnabled())
        self.assertTrue(switch.isChecked())
        self.assertIn('missing native client', switch.toolTip())
        self.assertNotIn('backend.debget', p.forms)
        with patch('dylathleen.view.qt.settings_form.QDesktopServices.openUrl') as browser:
            for key in ('backends', 'backend.common'):
                p.forms[key].findChild(QPushButton, 'guide_debget').click()
                self.assertEqual('https://github.com/wimpysworld/deb-get#install',
                                 browser.call_args.args[0].toString())
                browser.reset_mock()
        self.assertFalse(switch.isEnabled())
        self.assertTrue(switch.isChecked())

    def test_downloader_choices_explain_missing_tools(self):
        for clients in ((), ('axel',), ('aria2', 'axel')):
            with patch.object(self.manager.context.file_downloader, 'list_available_multithreaded_clients',
                              return_value=clients):
                self.window.show_settings()
                p = self.window.current_page
                combo = p.forms['download'].findChild(QComboBox, 'mthread_client')
                self.assertEqual(bool(clients), combo.isEnabled())
                self.assertEqual(len(clients) + 1, combo.count())
                self.assertIn('aria2c', combo.toolTip())
                self.assertIn('axel', combo.toolTip())
                if not clients:
                    self.assertEqual('No download tools found', combo.currentText())
                p.cancel()

    def test_disable_and_reenable_debget_updates_actions_and_keeps_filter(self):
        w = self.window
        app = FlatpakApplication(id='org.app', name='Editor', installed=True, version='1')
        old = DebGetApplication('Editor-old', None, ('1', 'installed'), 'github', '2', {})
        new = DebGetApplication('Editor-new', None, ('3', 'installed'), 'github', None, {})
        self.refresh_installed([app, old])
        self.filter_name('Edit')
        summary = w.inspector.summary
        initial = dict(installed=[app, old], states={FlatpakApplication: InventoryState.CHECKED,
                                                    DebGetApplication: InventoryState.CHECKED})
        summary.record(initial)
        summary.save_checked(initial)
        self.assertEqual('1', summary.count('any', 'updates'))
        for enabled in (False, True):
            packages = [app, new] if enabled else [app]
            result = SearchResult(packages, [], len(packages))
            result.inventory_states = {FlatpakApplication: InventoryState.CHECKED,
                                       DebGetApplication: InventoryState.CHECKED if enabled else InventoryState.UNAVAILABLE}
            with patch.object(self.manager, 'prepare'), patch.object(w, 'verify_warnings'), \
                    patch.object(self.manager, 'read_installed', return_value=result), \
                    patch('dylathleen.api.abstract.controller.SettingsView.save', autospec=True,
                          side_effect=lambda view, watcher: view.save_callback(view.component, watcher)
                          if view.controller is self.manager else (True, None)):
                w.show_settings()
                p = w.current_page
                switch = p.findChild(Switch, 'enable_debget')
                self.assertEqual(not enabled, switch.isChecked())
                switch.click()
                p.save()
                for _ in range(150):
                    QTest.qWait(20)
                    if w.current_page is None and self.manager.read_installed.called and w._progress_run is None:
                        break
                self.assertIsNone(w.current_page)
                self.manager.read_installed.assert_called_once()
                self.assertEqual(enabled, 'debget' in self.data['gems'])
                self.assertEqual(enabled, self.deb.is_enabled())
                self.assertEqual(enabled, any(a.manager is self.deb for a in w.custom_actions))
                self.assertEqual('Edit', w.input_name.text())
                self.assertEqual(enabled, 'debget' in summary.enabled)
                self.assertEqual(enabled, 'debget' in summary.saved)
                self.assertEqual(str(len(packages)), summary.count('any', 'installed'))
                self.assertEqual('0', summary.count('any', 'updates'))
                self.assertTrue(w.type_navigator.isVisible())
                self.assertEqual(enabled, bool(w.type_navigator.findItems('deb-get', Qt.MatchExactly)))
                self.assertTrue(w.type_navigator.isEnabled())

    def test_action_groups_follow_availability_and_confirm_reset(self):
        w = self.window
        self.deb.set_enabled(False)
        self.manager.reset_cache()
        w.show_backend_actions()
        page = w.current_page
        labels = [link.text() for link in page.links.values()]
        self.assertEqual('Common actions', labels[0])
        self.assertNotIn('deb-get', labels)
        self.assertEqual(sorted(labels[1:], key=str.casefold), labels[1:])
        self.assertIn('AppImage', labels)
        next(iter(page.links.values())).click()
        with patch.object(w.thread_custom_action, 'start') as start, \
                patch('dylathleen.view.qt.window.ConfirmationDialog.ask', return_value=False) as confirm:
            page.stack.currentWidget().findChildren(QPushButton)[1].click()
            confirm.assert_called_once()
            start.assert_not_called()
            self.assertIs(page, w.current_page)
        page.back()
        page.back()

    def test_search_descriptions_and_open_nested_fields_without_losing_edits(self):
        from PyQt5.QtCore import Qt
        w = self.window
        self.qt.setActiveWindow(w)
        w.show_settings()
        p = w.current_page
        p.search.setText('APPIMAGE directory')
        QTest.keyClick(p.search, Qt.Key_Return)
        self.assertIs(p.stack.currentWidget(), p.forms['backend.appimage'])
        field = p.findChild(QLineEdit, 'installation_dir')
        self.assertTrue(field.hasFocus())
        field.setText('/tmp/new folder')
        p.search.setText('nothing-matches-this')
        QTest.keyClick(p.search, Qt.Key_Return)
        self.assertIs(p.stack.currentWidget(), p.results)
        p.back()
        self.assertIs(p.stack.currentWidget(), p.forms['backend.appimage'])
        p.search.setText('SSL')
        self.assertEqual(1, p.results.count())
        QTest.keyClick(p.search, Qt.Key_Return)
        self.assertIs(p.stack.currentWidget(), p.forms['download'])
        self.assertTrue(p.findChild(Switch, 'download.check_ssl').hasFocus())
        p.search.setText('unsupported')
        QTest.keyClick(p.search, Qt.Key_Return)
        self.assertIs(p.stack.currentWidget(), p.forms['backend.debget'])
        self.assertEqual('/tmp/new folder', field.text())
