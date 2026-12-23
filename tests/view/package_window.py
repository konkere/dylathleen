import logging
import os
from argparse import Namespace
from time import monotonic
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from PyQt5.QtCore import QRect, Qt
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication

from dylathleen.api.abstract.controller import SearchResult
from dylathleen.gems.appimage.model import AppImage
from dylathleen.gems.flatpak.model import FlatpakApplication
from dylathleen.gems.snap.model import SnapApplication
from dylathleen.manage import new_manage_panel
from dylathleen.view.core.config import CoreConfigManager
from dylathleen.view.qt.package_table_delegate import UpgradeToggleButton
from dylathleen.view.qt.package_table_model import PackageColumn


class PackageWindowTest(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication(['test', '-platform', 'offscreen'])

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        home = patch.dict(os.environ, HOME=folder.name)
        home.start()
        self.addCleanup(home.stop)
        for module in ("view.qt.qt_utils", "view.qt.inventory_snapshot", "commons.icon_choices"):
            profile = patch(f"dylathleen.{module}.get_profile")
            paths = profile.start().return_value
            paths.preview = False
            paths.config_dir = paths.cache_dir = paths.data_dir = Path(folder.name)
            self.addCleanup(profile.stop)
        settings = patch('dylathleen.view.qt.inspector.QSettings')
        settings.start().return_value.value.return_value = ''
        self.addCleanup(settings.stop)
        # The settings panel rereads config.yml when opened. Keep it in sync with the test window.
        config_path = patch('dylathleen.view.core.config.FILE_PATH', str(Path(folder.name) / 'config.yml'))
        config_path.start()
        self.addCleanup(config_path.stop)
        config_manager = CoreConfigManager()
        config = config_manager.get_default_config()
        config['locale'] = 'en'
        config['download']['icons'] = False
        config_manager.save_config(config)
        args = Namespace(offline=True, settings=False, reset=False)
        with patch('dylathleen.manage.new_qt_application', return_value=self.qt):
            _, self.panel = new_manage_panel(args, config, logging.getLogger(__name__))
        self.window = self.panel.manage_window
        self.addCleanup(self.window.close)
        self.addCleanup(self.window.stop_notifying_package_states)
        with patch.object(self.window.thread_warnings, 'start'):
            self.window.show()

    def wait_for_action(self, window=None):
        window = window or self.window
        deadline = monotonic() + 5
        while not window.operation_progress.isHidden() and monotonic() < deadline:
            QTest.qWait(10)
        self.assertTrue(window.operation_progress.isHidden())

    def wait_for_table_layout(self):
        # Progress and window changes propagate through several parent widgets.
        # The table fits the columns on a subsequent event loop turn.
        table = self.window.table_apps

        def geometry():
            return table.geometry(), table.viewport().size(), table.horizontalHeader().length()

        deadline = monotonic() + 2
        previous = geometry()
        stable = 0
        while monotonic() < deadline:
            QTest.qWait(10)
            current = geometry()
            stable = stable + 1 if current == previous else 0
            if stable == 3:
                return
            previous = current
        self.fail(f'Table layout did not settle: {previous}')

    def wait_for_fitted_columns(self, table=None):
        table = table or self.window.table_apps
        deadline = monotonic() + 2
        while (table.horizontalHeader().length() != table.viewport().width() or
               table.horizontalScrollBar().maximum()):
            if monotonic() >= deadline:
                self.fail((table.viewport().width(), table.horizontalHeader().length(),
                           table.horizontalScrollBar().maximum()))
            QTest.qWait(10)

    def show_all_packages(self, window=None):
        """Updates and applications are the default filters when there are any. Show the whole list."""
        window = window or self.window
        for checkbox in (window.check_updates, window.check_apps):
            if checkbox.isCheckable() and checkbox.isChecked():
                QTest.mouseClick(checkbox, Qt.LeftButton)
                self.wait_for_action(window)
                self.assertFalse(checkbox.isChecked())

    def refresh_installed(self, packages, pkg_types=None, window=None):
        window = window or self.window
        manager = window.manager
        result = SearchResult(installed=packages, new=None, total=len(packages))
        with patch.object(manager, 'read_installed', return_value=result) as read, \
                patch.object(manager, 'get_managed_types', return_value={AppImage, FlatpakApplication}):
            window.begin_refresh_packages(pkg_types=pkg_types)
            self.wait_for_action(window)
            read.assert_called_once()
            self.assertEqual(pkg_types, read.call_args.kwargs['pkg_types'])

    def filter_name(self, text):
        self.window.input_name.set_text(text)
        self.window.input_name.search_button.click()
        self.wait_for_action()

    def select_type(self, package_type):
        types = self.window.type_navigator
        item = next(types.item(row) for row in range(types.count()) if types.item(row).data(Qt.UserRole) == package_type)
        QTest.mouseClick(types.viewport(), Qt.LeftButton, pos=types.visualItemRect(item).center())
        self.wait_for_action()
        self.assertIs(item, types.currentItem())
        return item

    def update_toggle(self, row=0):
        table = self.window.table_apps
        return table.indexWidget(table.model().index(row, PackageColumn.UPDATES)).findChild(UpgradeToggleButton)

    def full_view(self):
        window = self.window
        window._on_work_area_changed(QRect(0, 0, 1600, 900))
        window.resize(1280, 620)
        window.view_actions['full'].trigger()
        self.assertTrue(window.inspector.isVisible())
        return window.inspector

    def search_catalogue(self, word, installed=(), new=()):
        result = SearchResult(installed=list(installed), new=list(new), total=len(installed) + len(new))
        with patch.object(self.window.manager, 'search', return_value=result) as search, \
                patch.object(self.window.manager, 'get_managed_types', return_value={AppImage, SnapApplication, FlatpakApplication}):
            self.window.search_bar.set_text(word)
            self.window.search_bar.search_button.click()
            self.wait_for_action()
            search.assert_called_once_with(words=word, disk_loader=None, limit=-1)
