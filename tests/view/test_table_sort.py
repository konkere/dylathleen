from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from PyQt5.QtCore import QPoint, Qt
from PyQt5.QtTest import QTest

from dylathleen.api.abstract.model import PackageStatus
from dylathleen.gems.appimage.model import AppImage
from dylathleen.gems.flatpak.model import FlatpakApplication
from dylathleen.view.qt import qt_utils
from dylathleen.view.qt.package_table_model import PackageColumn as Column
from tests.view.package_window import PackageWindowTest


def flatpak(name, version, scope='user', update=True):
    return FlatpakApplication(id='org.example.' + name, name=name, installed=True, version=version,
                              installation=scope, update=update)


class TableSortTest(PackageWindowTest):
    def click(self, column):
        header = self.window.table_apps.horizontalHeader()
        x = header.sectionViewportPosition(column) + header.sectionSize(column) // 2
        point = QPoint(x, header.height() // 2)
        self.assertEqual(column, header.logicalIndexAt(point))
        QTest.mouseClick(header.viewport(), Qt.LeftButton, pos=point)

    def models(self):
        return [row.model for row in self.window.matched_packages]

    def test_name_sort_uses_visible_titles_in_both_directions_and_for_ties(self):
        spek = flatpak('Alexander Kojevnikov', '1')
        spek.application_title = 'Spek'
        editor = flatpak('The gedit team', '1')
        editor.application_title = 'gedit'
        self.refresh_installed([spek, flatpak('bin', '1'), editor])
        table = self.window.table_apps.model()

        def names():
            return [table.index(i, Column.NAME).data() for i in range(table.rowCount())]

        ascending = ['bin', 'gedit', 'Spek']
        self.assertEqual(ascending, names())
        self.click(Column.NAME)
        self.assertEqual(ascending[::-1], names())
        self.click(Column.NAME)
        self.assertEqual(ascending, names())
        self.click(Column.VERSION)
        self.assertEqual(ascending, names())

    def test_sort_moves_active_scope_between_pages_and_preserves_marks_and_targets(self):
        w = self.window
        w.display_limit = 1
        panel = self.full_view()
        system, user = (flatpak('App', '2', scope) for scope in ('system', 'user'))
        other = flatpak('Beta', '1')
        self.refresh_installed([user, other, system])
        header = w.table_apps.horizontalHeader()
        self.assertTrue(header.isSortIndicatorShown())
        self.assertEqual(Column.NAME, header.sortIndicatorSection())
        self.assertEqual(Qt.AscendingOrder, header.sortIndicatorOrder())
        self.assertEqual([system, user, other], self.models())
        w.table_apps.selectRow(0)
        self.update_toggle().click()
        self.click(Column.VERSION)
        self.assertEqual([other, system, user], self.models())
        self.assertEqual(1, w.page_index)
        self.assertIs(system, panel.active.model)
        self.assertFalse(panel.active.update_checked)
        w.thread_update.prepare_packages(w.matched_packages)
        self.click(Column.VERSION)
        self.assertEqual(Qt.DescendingOrder, header.sortIndicatorOrder())
        self.assertEqual(0, w.page_index)
        self.assertIs(system, panel.active.model)
        self.assertEqual([system, user, other], self.models())
        self.assertEqual((other, user), w.thread_update._targets)
        with patch.object(w.thread_update, 'start'):
            w.upgrade_package(panel.active)
            self.assertEqual((system,), w.thread_update._targets)
            w._finish_action()

    def test_update_flag_is_independent_of_marks_and_versions(self):
        w = self.window
        alpha, beta, gamma = flatpak('A', '10'), flatpak('B', '2', update=False), flatpak('C', '1')
        self.refresh_installed([gamma, beta, alpha])
        self.show_all_packages()
        self.update_toggle().click()
        self.click(Column.UPDATES)
        self.assertEqual([beta, alpha, gamma], self.models())
        self.click(Column.UPDATES)
        self.assertEqual([alpha, gamma, beta], self.models())
        self.click(Column.ACTIONS)
        self.assertEqual(Column.UPDATES, w.table_apps.horizontalHeader().sortIndicatorSection())
        self.assertFalse(w.pkgs[0].update_checked)

    def test_queries_reset_temporary_sort_and_only_normal_sort_survives_restart(self):
        w = self.window
        header = w.table_apps.horizontalHeader()
        alpha, tool, tool2 = flatpak('Atool', '1'), flatpak('Tool', '2'), flatpak('Tool2', '10')
        packages = [alpha, tool, tool2]
        self.refresh_installed(packages)
        with TemporaryDirectory() as directory, patch.object(
                qt_utils, 'get_profile', return_value=SimpleNamespace(preview=True, config_dir=Path(directory))):
            self.click(Column.VERSION)
            self.click(Column.VERSION)
            self.assertEqual([tool2, tool, alpha], self.models())
            self.filter_name('TOOL')
            self.assertFalse(header.isSortIndicatorShown())
            self.assertEqual([tool, tool2, alpha], self.models())
            self.click(Column.NAME)
            self.assertEqual(packages, self.models())
            self.filter_name('too')
            self.assertEqual([tool, tool2, alpha], self.models())
            self.filter_name('missing')
            self.assertFalse(self.models())
            self.filter_name('')
            self.assertEqual([tool2, tool, alpha], self.models())
            self.search_catalogue('TOOL', installed=packages)
            self.assertEqual([tool, tool2, alpha], self.models())
            self.click(Column.NAME)
            self.assertEqual(packages, self.models())
            w.check_updates.click()
            self.wait_for_action()
            self.assertEqual(packages, self.models())
            self.search_catalogue('too', installed=packages)
            self.assertEqual([tool, tool2, alpha], self.models())
            self.click(Column.NAME)
            w.search_bar.clear()
            w.search_bar.search_button.click()
            self.wait_for_action()
            self.assertEqual([tool2, tool, alpha], self.models())
            second = type(w)(w.i18n, w.icon_cache, w.manager, w.config, w.context,
                             w.http_client, w.logger, w.icon_app)
            try:
                restored = second.table_apps.horizontalHeader()
                self.assertEqual(Column.VERSION, restored.sortIndicatorSection())
                self.assertEqual(Qt.DescendingOrder, restored.sortIndicatorOrder())
            finally:
                second.close()

    def test_sorted_heading_fits_when_the_description_can_yield_space(self):
        self.full_view()
        self.window.resize(1170, 620)
        self.refresh_installed([flatpak('Editor', '1')])
        self.click(Column.PUBLISHER)
        QTest.qWait(50)
        self.wait_for_fitted_columns()
        header = self.window.table_apps.horizontalHeader()
        self.assertGreaterEqual(header.sectionSize(Column.PUBLISHER), header.sectionSizeHint(Column.PUBLISHER))

    def test_long_localized_headings_yield_before_row_controls_at_small_width(self):
        table = self.window.table_apps
        headers = list(table.model()._headers)
        headers[Column.INSTALLATION] = 'Installation der Anwendung'
        headers[Column.ACTIONS] = 'Verfügbare Aktionen'
        headers[Column.UPDATES] = 'Aktualisierungen vormerken'
        table.model()._headers = tuple(headers)
        # A window manager can maximize the window on a small logical screen.
        # Constrain the table itself so the translated headings cannot all fit.
        table.setMaximumWidth(500)
        self.refresh_installed([flatpak('Editor', '1')])
        self.wait_for_fitted_columns()
        header = table.horizontalHeader()
        self.assertLessEqual(table.viewport().width(), table.maximumWidth())
        self.assertLess(header.sectionSize(Column.INSTALLATION), header.sectionSizeHint(Column.INSTALLATION))
        for column in table.CONTROL_COLUMNS:
            control = table.indexWidget(table.model().index(0, column))
            self.assertIsNotNone(control, column)
            self.assertGreaterEqual(header.sectionSize(column), control.minimumSizeHint().width())

    def test_partial_refresh_does_not_group_backend_or_change_sort(self):
        self.window.display_limit = 1
        image = AppImage(name='B', version='3', install_id='b', installed=True)
        a, c = flatpak('A', '4', update=False), flatpak('C', '2', update=False)
        self.refresh_installed([image, a, c])
        self.click(Column.VERSION)
        self.assertEqual([c, image, a], self.models())
        self.window.table_apps.selectRow(0)
        a2, c2 = flatpak('A', '1', update=False), flatpak('C', '12', update=False)
        self.refresh_installed([c2, a2], {FlatpakApplication})
        self.assertEqual([a2, image, c2], self.models())
        self.assertEqual(2, self.window.page_index)
        self.assertIs(c2, self.window.table_apps.active_package().model)
        self.refresh_installed([image, c2, a2])
        self.assertEqual([a2, image, c2], self.models())
        self.assertIs(c2, self.window.table_apps.active_package().model)

    def test_metadata_from_another_page_can_change_relevance(self):
        w = self.window
        w.display_limit = 1
        first, late = flatpak('A', '1'), flatpak('B', '1')
        first.description = 'editor'
        late.status = PackageStatus.LOADING_DATA
        self.search_catalogue('editor', installed=[late, first])
        self.assertIs(first, w.pkgs[0].model)
        w._begin_action('Loading')
        late.description = 'editor'
        first.description = None
        late.status = PackageStatus.READY
        for _ in range(50):
            QTest.qWait(20)
            if w._pending_metadata:
                break
        self.assertIs(first, w.pkgs[0].model)
        self.assertTrue(w._pending_metadata)
        w._finish_action()
        for _ in range(50):
            QTest.qWait(20)
            if w.pkgs[0].model is late:
                break
        self.assertIs(late, w.pkgs[0].model)
