from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PyQt5.QtCore import Qt
from PyQt5.QtTest import QTest

from dylathleen.api.abstract.controller import InventoryState
from dylathleen.gems.flatpak.model import FlatpakApplication
from dylathleen.view.qt.inventory_snapshot import load_inventory, save_inventory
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
                self.assertEqual('Editor', table.model().index(0, 0).data())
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
