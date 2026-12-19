from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PyQt5.QtCore import Qt
from PyQt5.QtTest import QTest
from PyQt5.QtGui import QIcon
from PyQt5.QtWidgets import QPushButton

from dylathleen.api.abstract.controller import InventoryState
from dylathleen.gems.debget.model import DebGetApplication
from dylathleen.gems.flatpak.model import FlatpakApplication
from dylathleen.view.qt.inspector import BACKENDS
from dylathleen.view.qt.inventory_snapshot import load_inventory, save_inventory
from dylathleen.view.qt.package_table_model import PackageColumn, PackageTableModel
from tests.view.package_window import PackageWindowTest


class SnapshotTest(PackageWindowTest):
    def setUp(self):
        super().setUp()
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'list.json'
        location = patch('dylathleen.view.qt.inventory_snapshot.snapshot_path', return_value=self.path)
        location.start()
        self.addCleanup(location.stop)
        self.result = dict(installed=[FlatpakApplication(id='a', name='Editor', version='1', installed=True)],
                           types=None, states={FlatpakApplication: InventoryState.CHECKED})

    def types(self):
        nav = self.window.type_navigator
        return [nav.item(i).data(Qt.UserRole) for i in range(1, nav.count())]

    def test_startup_has_coloured_disabled_types_until_first_success(self):
        w = self.window
        nav = w.type_navigator
        with patch.object(w.thread_refresh, 'start'), patch.object(w.manager, 'get_managed_types',
                                                                  side_effect=AssertionError('dependency probe')):
            w.begin_refresh_packages()
            for mode in ('normal', 'compact', 'full'):
                w._change_view(mode)
                self.qt.processEvents()
                self.assertTrue(nav.isVisible())
                self.assertFalse(nav.isEnabled())
                self.assertEqual(sorted(BACKENDS.values(), key=str.casefold), self.types())
                for i in range(1, nav.count()):
                    icon = nav.item(i).icon()
                    self.assertFalse(icon.isNull())
                    self.assertEqual(icon.pixmap(16, 16).toImage(), icon.pixmap(16, 16, QIcon.Disabled).toImage())
                QTest.mouseClick(nav.viewport(), Qt.LeftButton, pos=nav.visualItemRect(nav.item(2)).center())
                self.assertEqual(0, nav.currentRow())
            w._finish_refresh_packages(dict(installed=None, types=None))
            self.assertTrue(nav.isVisible())
            self.assertFalse(nav.isEnabled())
            w.begin_refresh_packages()
            deb = DebGetApplication('demo', None, ('1', 'installed'), 'github', None, {})
            w._finish_refresh_packages(dict(self.result, installed=[*self.result['installed'], deb],
                                                states={FlatpakApplication: InventoryState.CHECKED,
                                                        DebGetApplication: InventoryState.CHECKED}))
            self.assertTrue(nav.isEnabled())
            self.assertEqual(['debget', 'flatpak'], self.types())
            self.select_type('debget')
            self.assertEqual([deb], [row.model for row in w.pkgs])

    def test_disabled_backend_is_pruned_from_both_startup_views(self):
        w = self.window
        panel = self.full_view()
        deb = DebGetApplication('old', None, ('1', 'installed'), 'github', '2', {})
        save_inventory(dict(self.result, installed=[*self.result['installed'], deb]))
        w.manager.map[DebGetApplication].set_enabled(False)
        with patch('dylathleen.view.qt.window.get_profile') as profile, patch.object(w.thread_refresh, 'start'):
            profile.return_value.preview = True
            w.begin_refresh_packages()
            self.assertNotIn('debget', self.types())
            self.assertTrue(w.type_navigator.isVisible())
            self.assertFalse(w.type_navigator.isEnabled())
            self.assertEqual(1, w._snapshot.model().rowCount())
            self.assertIsNone(panel.widget().findChild(QPushButton, 'debget_installed'))
            self.assertEqual([], load_inventory({'debget'}))
            w._finish_refresh_packages(dict(self.result, states={FlatpakApplication: InventoryState.CHECKED,
                                                                 DebGetApplication: InventoryState.UNAVAILABLE}))
            self.assertNotIn('debget', panel.summary.states)
            self.assertEqual('1', panel.summary.count('any', 'installed'))
            self.assertEqual('0', panel.summary.count('any', 'updates'))
            w.manager.map[DebGetApplication].set_enabled(True)
            w.begin_refresh_packages()
            w._finish_refresh_packages(self.result)
            self.assertIsNotNone(panel.widget().findChild(QPushButton, 'debget_installed'))
            self.assertEqual(InventoryState.UNAVAILABLE, panel.summary.states['debget'])
            self.assertEqual('—', panel.summary.count('debget', 'updates'))

    def test_single_registered_type_and_no_startup_read(self):
        w = self.window
        with patch.dict(w.manager.map, {FlatpakApplication: w.manager.map[FlatpakApplication]}, clear=True):
            w.inspector.summary.configure(w.manager)
            w.load_without_packages()
            self.assertTrue(w.type_navigator.isVisible())
            self.assertFalse(w.type_navigator.isEnabled())
            self.assertEqual(['flatpak'], self.types())

    def test_only_complete_installed_lists_replace_snapshot(self):
        self.assertEqual([], load_inventory({'flatpak'}))
        save_inventory(self.result)
        self.assertEqual([], load_inventory(set()))
        for state in (InventoryState.FAILED, InventoryState.INCOMPLETE, InventoryState.UNAVAILABLE):
            save_inventory(dict(self.result, installed=[], states={FlatpakApplication: state}))
        save_inventory(dict(self.result, installed=[], requested={FlatpakApplication}))
        self.assertEqual([('Editor', '1', 'Flatpak')], load_inventory({'flatpak'}))
        save_inventory(dict(self.result, installed=[]))
        self.assertEqual([], load_inventory({'flatpak'}))
        for bad in ('[["a", "1", "flatpak"], 42]', 'bad', '[["a", "1", "unknown"]]'):
            self.path.write_text(bad)
            self.assertEqual([], load_inventory({'flatpak'}))

    def test_saved_grid_matches_live_columns_and_heights_after_fresh_inventory(self):
        w = self.window
        self.full_view()
        app = self.result['installed'][0]
        app.update = True
        app.latest_version = '2'
        w.update_pkgs([app], as_installed=True)
        QTest.qWait(40)
        w._saved_table = {'widths': w.table_apps.column_preferences()}
        save_inventory(self.result)
        w._show_snapshot()

        def grid(table):
            return [table.columnWidth(column) for column in PackageColumn], table.rowHeight(0)

        sizes = {}
        for mode in ('full', 'normal', 'compact'):
            w._change_view(mode)
            QTest.qWait(35)
            sizes[mode] = grid(w._snapshot)
            self.assertGreater(w._snapshot.columnWidth(PackageColumn.UPDATES), 0)
        w.update_pkgs([app], as_installed=True)
        for mode in sizes:
            w._change_view(mode)
            QTest.qWait(35)
            self.assertEqual(sizes[mode], grid(w.table_apps), mode)

    def test_delayed_failed_and_retried_first_read(self):
        w = self.window
        save_inventory(self.result)
        preview = patch('dylathleen.view.qt.window.get_profile')
        preview.start().return_value.preview = True
        self.addCleanup(preview.stop)
        with patch.object(w.manager, 'get_managed_types', return_value={FlatpakApplication}), \
                patch.object(w.thread_refresh, 'start'), patch.object(w, 'begin_launch_package') as launch:
            w.begin_refresh_packages()
            for mode in ('full', 'compact', 'normal'):
                w._change_view(mode)
                self.qt.processEvents()
                table = w._snapshot
                self.assertTrue(table.isVisible())
                self.assertEqual('Editor', table.model().index(0, PackageColumn.NAME).data())
                self.assertEqual(len(PackageColumn), table.model().columnCount())
                self.assertEqual(w.table_apps.font().pixelSize(), table.font().pixelSize())
                for col in PackageColumn:
                    self.assertEqual(w.table_apps.isColumnHidden(col), table.isColumnHidden(col))
                    self.assertIsNone(table.model().index(0, col).data(PackageTableModel.PackageRole))
                self.assertEqual('Flatpak', table.model().index(0, PackageColumn.TYPE).data(Qt.UserRole))
                self.assertFalse(table.isEnabled())
                self.assertFalse(table.model().flags(table.model().index(0, 0)))
                QTest.mouseDClick(table.viewport(), Qt.LeftButton)
                QTest.keyClick(table, Qt.Key_Return)
                QTest.keyClick(table, Qt.Key_Space)
                self.assertFalse(table.selectionModel().hasSelection())
                self.assertIsNone(w.table_apps.active_package())
                self.assertFalse(w.pkgs_installed)
            w._finish_refresh_packages(dict(installed=None, types=None))
            self.assertFalse(table.isEnabled())
            self.assertEqual(w.i18n['inventory.stale'], w.label_displayed.text())
            self.assertFalse(w.bt_upgrade.isVisible())
            launch.assert_not_called()
            self.result['installed'][0].version = '2'
            w.begin_refresh_packages()
            w._finish_refresh_packages(self.result)
            self.assertIsNone(w._snapshot)
            self.assertTrue(w.table_apps.isEnabled())
            self.assertEqual('2', w.pkgs_installed[0].model.version)
