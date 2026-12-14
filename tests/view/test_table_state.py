from unittest.mock import patch

from PyQt5.QtTest import QTest

from dylathleen.gems.appimage.model import AppImage
from dylathleen.gems.flatpak.model import FlatpakApplication
from dylathleen.view.qt.package_table_model import PackageColumn as Column
from tests.view.package_window import PackageWindowTest


def flatpak(index, **kwargs):
    return FlatpakApplication(id=f'org.test.App{index}', name=f'App {index}', installed=True, **kwargs)


class TableGeometryTest(PackageWindowTest):
    def widths(self):
        QTest.qWait(50)
        table = self.window.table_apps
        self.assertEqual(0, table.horizontalScrollBar().maximum())
        return tuple(table.columnWidth(col) for col in Column)

    def test_full_selection_drives_widths_before_paging_and_survives_refresh(self):
        w = self.window
        table = w.table_apps
        w.resize(1400, 620)
        w.display_limit = 16
        apps = [flatpak(i, version='1', update=True) for i in range(16)]
        last = flatpak(20, version='2.' + '3' * 40, update=True, origin='Publisher ' * 10)
        last.name = 'Z' * 80
        self.refresh_installed([*apps, last])
        self.assertNotIn(last, [pkg.model for pkg in w.pkgs])
        initial = self.widths()
        self.assertGreaterEqual(initial[Column.UPDATES], table.horizontalHeader().sectionSizeHint(Column.UPDATES))
        self.assertGreater(initial[Column.NAME], 150)
        self.assertGreater(initial[Column.VERSION], 170)
        self.assertGreater(initial[Column.PUBLISHER], 100)
        self.assertTrue(table.verticalScrollBar().isVisible())
        with patch.object(table, '_measure_columns', wraps=table._measure_columns) as measure:
            w.next_page.click()
            self.assertEqual(initial, self.widths())
            self.assertFalse(table.verticalScrollBar().isVisible())
            w.previous_page.click()
            for column in (Column.NAME, Column.VERSION, Column.PUBLISHER, Column.UPDATES):
                table.horizontalHeader().sectionClicked.emit(column)
                self.assertEqual(initial, self.widths())
            w.pkgs[0].model.version = 'new'
            w._update_package_data(w.pkgs[0])
            QTest.qWait(140)
            self.assertEqual(initial, self.widths())
            refreshed = [flatpak(i, version='2', update=True) for i in range(17)]
            for types in ({FlatpakApplication}, None):
                self.refresh_installed(refreshed, types)
                self.assertEqual(initial, self.widths())
            measure.assert_not_called()
        self.filter_name('App 1')
        filtered = self.widths()
        self.assertLess(filtered[Column.NAME], initial[Column.NAME])
        w.resize(850, 620)
        self.assertLess(sum(self.widths()), sum(filtered))

    def test_later_runtime_buttons_fit_and_modes_do_not_depend_on_page(self):
        w = self.window
        w.display_limit = 1
        w.resize(1200, 610)
        runtime = flatpak(9, runtime=True, version='24.08', branch='24.08', pin_rules=[],
                          installation='user', ref='runtime/org.test.App9/x86_64/24.08', runtime_apps=[])
        self.refresh_installed([AppImage(name='A', installed=True, install_id='a'), runtime])
        self.show_all_packages()
        table = w.table_apps
        for mode in ('normal', 'compact', 'full'):
            w.view_actions[mode].trigger()
            widths = self.widths()
            w.next_page.click()
            self.assertEqual(widths, self.widths())
            self.assertIs(runtime, w.pkgs[0].model)
            for col in (Column.VERSION, Column.DESCRIPTION):
                editor = table.indexWidget(table.model().index(0, col))
                self.assertGreaterEqual(editor.width(), editor.minimumSizeHint().width())
            w.previous_page.click()
            self.assertEqual(widths, self.widths())
