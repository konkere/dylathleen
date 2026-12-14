from unittest.mock import patch

from PyQt5.QtCore import Qt
from PyQt5.QtTest import QTest

from dylathleen.gems.flatpak.model import FlatpakApplication
from dylathleen.view.qt.pages import WorkspacePage
from tests.view.package_window import PackageWindowTest


class WorkspacePagesTest(PackageWindowTest):
    def test_round_trip_preserves_the_live_table(self):
        w = self.window
        w.display_limit = 25
        self.refresh_installed([FlatpakApplication(id=str(i), name=f'App {i}', installed=True, update=True,
                                                   version='1') for i in range(60)])
        for mode in ('full', 'normal', 'compact'):
            w.view_actions[mode].trigger()
            w.resize(1350, 490)
            w._change_page(1 - w.page_index)
            w.table_apps.selectRow(12)
            w.pkgs[12].update_checked = False
            QTest.qWait(60)
            bar = w.table_apps.verticalScrollBar()
            bar.setValue(bar.maximum() // 2)
            before = w.size(), w.pkgs[12], bar.value()
            w.open_page(WorkspacePage)
            self.assertFalse(w.inspector.isVisible())
            self.assertFalse(w.table_apps.isVisible())
            self.assertTrue(w.navigator.isVisible())
            self.assertFalse(w.type_navigator.isEnabled())
            QTest.keyClick(w.current_page, Qt.Key_Escape)
            QTest.qWait(40)
            self.assertTrue(w.table_apps.isVisible())
            self.assertEqual(before, (w.size(), w.pkgs[12], bar.value()))
            self.assertEqual((1, 12, False), (w.page_index, w.table_apps.currentIndex().row(), w.pkgs[12].update_checked))

    def test_guard_applies_to_back_switch_and_close(self):
        w = self.window
        w.open_page(WorkspacePage)
        page = w.current_page
        with patch.object(page, 'can_leave', return_value=False):
            w.installed_button.click()
            self.assertFalse(w.close())
            self.assertIs(page, w.current_page)
        w.installed_button.click()
        self.assertIsNone(w.current_page)
        w._begin_action('busy')
        w.open_page(WorkspacePage)
        self.assertIsNone(w.current_page)
        w._finish_action()
