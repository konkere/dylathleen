from unittest.mock import patch

from PyQt5.QtCore import Qt, QSize
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QComboBox, QLabel, QPushButton, QScrollArea

from dylathleen.gems.flatpak.model import FlatpakApplication
from dylathleen.view.core.profile import get_profile
from dylathleen.view.qt.about import AboutDialog, AboutPage, PROJECT_URL, LICENSE_URL
from dylathleen.view.qt.settings import LeaveSettingsDialog
from dylathleen.view.qt.pages import WorkspacePage
from tests.view.package_window import PackageWindowTest


class WorkspacePagesTest(PackageWindowTest):
    def test_about_preserves_capitalized_version_label(self):
        about = AboutDialog(dict(self.window.config, locale='de'))
        self.addCleanup(about.deleteLater)
        self.assertEqual(f'Version {get_profile().version}', about.findChild(QLabel, 'app_version').text())

    def test_translated_about_dialog_fits_a_small_work_area(self):
        config = dict(self.window.config, locale='ca')
        area = QSize(460, 315)
        with patch('dylathleen.view.qt.qt_utils.dialog_work_area', return_value=area):
            about = AboutDialog(config)
        self.addCleanup(about.deleteLater)
        about.show()
        QTest.qWait(20)
        self.assertEqual(about.size(), about.size().boundedTo(area))
        scroll = about.findChild(QScrollArea)
        self.assertEqual(0, scroll.horizontalScrollBar().maximum())
        for name in ('project_link', 'app_license', 'app_trouble_answer'):
            label = scroll.widget().findChild(QLabel, name)
            self.assertGreaterEqual(label.height(), label.heightForWidth(label.width()), label.text())
        scroll.verticalScrollBar().setValue(scroll.verticalScrollBar().maximum())
        self.assertTrue(scroll.viewport().rect().contains(
            label.mapTo(scroll.viewport(), label.rect().bottomLeft())))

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
            w.about_button.click()
            self.assertIsInstance(w.current_page, AboutPage)
            self.assertIs(w.current_page.window(), w)
            self.assertIn(get_profile().version, w.current_page.findChild(QLabel, 'app_version').text())
            for key, url in (('project_link', PROJECT_URL), ('app_license', LICENSE_URL)):
                link = w.current_page.findChild(QLabel, key)
                self.assertTrue(link.openExternalLinks())
                self.assertIn(url, link.text())
                self.assertTrue(link.textInteractionFlags() & Qt.LinksAccessibleByKeyboard)
            self.assertFalse(w.inspector.isVisible())
            self.assertFalse(w.table_apps.isVisible())
            self.assertTrue(w.navigator.isVisible())
            self.assertFalse(w.type_navigator.isEnabled())
            QTest.keyClick(w.current_page, Qt.Key_Escape)
            QTest.qWait(40)
            self.assertTrue(w.table_apps.isVisible())
            self.assertEqual(before, (w.size(), w.pkgs[12], bar.value()))
            self.assertEqual((1, 12, False), (w.page_index, w.table_apps.currentIndex().row(), w.pkgs[12].update_checked))

    def test_about_obeys_settings_guard_and_returns_to_applications(self):
        w = self.window
        self.refresh_installed([])
        w.show_settings()
        settings = w.current_page
        themes = settings.forms['appearance'].findChild(QComboBox, 'theme')
        themes.setCurrentIndex((themes.currentIndex() + 1) % themes.count())
        with patch.object(LeaveSettingsDialog, 'exec_', side_effect=[0, LeaveSettingsDialog.DISCARD]):
            w.about_button.click()
            self.assertIs(w.current_page, settings)
            w.about_button.click()
        self.assertIsInstance(w.current_page, AboutPage)
        w.current_page.findChild(QPushButton).click()
        self.assertIsNone(w.current_page)
        self.assertTrue(w.table_apps.isVisible())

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
