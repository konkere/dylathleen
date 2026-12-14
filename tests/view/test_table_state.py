from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from PyQt5.QtTest import QTest

from dylathleen.gems.appimage.model import AppImage
from dylathleen.gems.flatpak.model import FlatpakApplication
from dylathleen.view.qt import qt_utils
from dylathleen.view.qt.table_state import SETTINGS_KEY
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


class TableStateTest(PackageWindowTest):
    def setUp(self):
        super().setUp()
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        profile = SimpleNamespace(preview=True, config_dir=Path(temp.name))
        preview = patch.object(qt_utils, 'get_profile', return_value=profile)
        preview.start()
        self.addCleanup(preview.stop)
        self.window.display_limit = 24
        self.window.resize(780, 520)

    def restart(self, models, limit=24):
        first = self.window
        first.close()
        second = type(first)(first.i18n, first.icon_cache, first.manager, first.config, first.context,
                             first.http_client, first.logger, first.icon_app)
        second.display_limit = limit
        self.addCleanup(second.close)
        self.addCleanup(second.stop_notifying_package_states)
        self.window = second
        with patch.object(second.thread_warnings, 'start'):
            second.show()
        self.refresh_installed(models)
        QTest.qWait(70)
        return second.table_apps

    def test_restart_matches_scope_page_column_scroll_and_widths_without_replaying_marks(self):
        w = self.window
        table = w.table_apps
        apps = [flatpak(i, update=True, version='1') for i in range(48)]
        apps[0].name = 'App 0 ' + 'W' * 40
        apps[30].installation = 'system'
        user = flatpak(30, update=True, installation='user', version='1')
        self.refresh_installed([user, *apps])
        w.next_page.click()
        QTest.qWait(60)
        index = next(i for i, row in enumerate(w.pkgs) if row.model is user)
        table.setCurrentIndex(table.model().index(index, Column.VERSION))
        self.update_toggle(index).click()
        self.assertFalse(table.active_package().update_checked)
        table.verticalScrollBar().setValue(5)
        QTest.qWait(40)
        top = w.pkgs[table.rowAt(0)].key
        self.assertEqual(5, table.rowAt(0))
        widths = [table.columnWidth(c) for c in Column]
        updated_user = flatpak(30, update=True, installation='user', version='2')
        refreshed = [flatpak(i, update=True, version='2') for i in range(48)]
        refreshed[30].installation = 'system'
        table = self.restart([*refreshed, updated_user])
        self.assertEqual(1, self.window.page_index)
        self.assertIs(updated_user, table.active_package().model)
        self.assertTrue(table.active_package().update_checked)
        self.assertEqual(Column.VERSION, table.currentIndex().column())
        self.assertEqual(top, self.window.pkgs[table.rowAt(0)].key)
        self.assertEqual(widths, [table.columnWidth(c) for c in Column])

    def test_refresh_and_restart_keep_scroll_without_selecting_a_row(self):
        apps = [flatpak(i) for i in range(48)]
        self.refresh_installed(apps)
        w = self.window
        w.next_page.click()
        QTest.qWait(50)
        w.table_apps.verticalScrollBar().setValue(4)
        self.refresh_installed([flatpak(i) for i in range(1, 49)], {FlatpakApplication})
        QTest.qWait(60)
        self.assertEqual(1, w.page_index)
        self.assertEqual('App 28', w.pkgs[w.table_apps.rowAt(0)].name)
        table = self.restart(apps)
        self.assertEqual(1, self.window.page_index)
        self.assertEqual(4, table.rowAt(0))
        self.assertIsNone(table.active_package())

    def test_unscrolled_restart_shows_the_new_first_row(self):
        self.window.display_limit = 1
        self.refresh_installed([flatpak(2), flatpak(3)])
        table = self.restart([flatpak(1), flatpak(2), flatpak(3)], limit=1)
        self.assertEqual(0, self.window.page_index)
        self.assertEqual('App 1', self.window.pkgs[0].name)
        self.assertIsNone(table.active_package())

    def test_temporary_search_does_not_replace_inventory_or_save_text(self):
        apps = [flatpak(i) for i in range(30)]
        self.refresh_installed(apps)
        self.window.next_page.click()
        self.window.table_apps.selectRow(2)
        self.search_catalogue('private-query', new=[AppImage(name='private-query', catalogue_id='secret')])
        self.window.table_apps.selectRow(0)
        table = self.restart(apps, limit=10)
        self.assertEqual(2, self.window.page_index)
        self.assertIs(apps[26], table.active_package().model)
        settings = qt_utils.preview_window_settings()
        self.assertNotIn('private-query', settings.value(SETTINGS_KEY))
        self.assertNotIn('org.test.', settings.value(SETTINGS_KEY))

    def test_removed_identity_and_invalid_settings_do_not_select_a_substitute(self):
        self.refresh_installed([flatpak(1, installation='user')])
        self.window.table_apps.selectRow(0)
        table = self.restart([flatpak(1, installation='system')])
        self.assertIsNone(table.active_package())
        self.window.close()
        settings = qt_utils.preview_window_settings()
        settings.setValue(SETTINGS_KEY, '{broken')
        settings.sync()
        table = self.restart([flatpak(1)])
        self.assertIsNone(table.active_package())
        self.assertEqual(0, self.window.page_index)
