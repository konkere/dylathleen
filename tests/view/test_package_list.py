import logging
from argparse import Namespace
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication, QPushButton, QTableWidget, QWidget

from dylathleen.api.abstract.controller import SearchResult
from dylathleen.gems.appimage.model import AppImage
from dylathleen.gems.bin.model import BinApplication
from dylathleen.gems.debget import catalogue
from dylathleen.gems.debget.controller import DebGetManager
from dylathleen.gems.debget.model import DebGetApplication
from dylathleen.gems.flatpak.model import FlatpakApplication
from dylathleen.gems.snap.model import SnapApplication
from dylathleen.manage import new_manage_panel
from dylathleen.view.core.config import CoreConfigManager
from dylathleen.view.qt.apps_table import PackagesTable
from dylathleen.view.qt.window import BT_INSTALLED, BT_REFRESH, SEARCH_BAR
from dylathleen.view.util.translation import get_locale_keys


class PackageListTest(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication(['test', '-platform', 'offscreen'])

    def setUp(self):
        config = CoreConfigManager().get_default_config()
        config['locale'] = 'en'
        config['download']['icons'] = False
        args = Namespace(offline=True, settings=False, reset=False)
        with patch('dylathleen.manage.new_qt_application', return_value=self.qt):
            _, self.panel = new_manage_panel(args, config, logging.getLogger(__name__))
        self.window = self.panel.manage_window
        self.addCleanup(self.window.close)
        self.addCleanup(self.window.stop_notifying_package_states)
        with patch.object(self.window.thread_warnings, 'start'):
            self.window.show()

    def wait_for_action(self):
        deadline = monotonic() + 5
        while not self.window.operation_progress.isHidden() and monotonic() < deadline:
            QTest.qWait(10)
        self.assertTrue(self.window.operation_progress.isHidden())

    def refresh_installed(self, packages, pkg_types=None):
        manager = self.window.manager
        result = SearchResult(installed=packages, new=None, total=len(packages))
        with patch.object(manager, 'read_installed', return_value=result) as read, \
                patch.object(manager, 'get_managed_types', return_value={AppImage, FlatpakApplication}):
            self.window.begin_refresh_packages(pkg_types=pkg_types)
            self.wait_for_action()
            read.assert_called_once()
            self.assertEqual(pkg_types, read.call_args.kwargs['pkg_types'])

    def filter_name(self, text):
        self.window.input_name.set_text(text)
        self.window.input_name.search_button.click()
        self.wait_for_action()

    def search_catalogue(self, word, installed=(), new=()):
        result = SearchResult(installed=list(installed), new=list(new), total=len(installed) + len(new))
        with patch.object(self.window.manager, 'search', return_value=result) as search, \
                patch.object(self.window.manager, 'get_managed_types', return_value={AppImage, SnapApplication}):
            self.window.search_bar.set_text(word)
            self.window.search_bar.search_button.click()
            self.wait_for_action()
            search.assert_called_once_with(words=word, disk_loader=None, limit=-1)

    def test_repeated_inventory_filters_reset_page_and_update_the_range(self):
        window = self.window
        window.display_limit = 2
        packages = [AppImage(name=name, installed=True)
                    for name in ('Alpha tool', 'Beta tool', 'Gamma', 'Toolbox')]
        self.refresh_installed(packages)
        self.assertEqual('1–2 of 4', window.label_displayed.text())
        self.assertFalse(window.previous_page.isEnabled())
        window.next_page.click()
        self.assertEqual('3–4 of 4', window.label_displayed.text())
        self.assertTrue(window.previous_page.isEnabled())
        self.assertFalse(window.next_page.isEnabled())

        self.filter_name('  TOOL  ')
        self.assertEqual('1–2 of 3', window.label_displayed.text())
        self.assertEqual([packages[3], packages[0]], [row.model for row in window.pkgs])
        window.next_page.click()
        self.assertEqual('3–3 of 3', window.label_displayed.text())
        self.assertIs(window.pkgs[0].model, packages[1])

        self.filter_name('missing')
        self.assertEqual('0', window.label_displayed.text())
        self.assertEqual(0, window.table_apps.rowCount())
        self.assertTrue(window.previous_page.isHidden())
        self.assertTrue(window.next_page.isHidden())

        self.filter_name('')
        self.assertEqual('1–2 of 4', window.label_displayed.text())
        self.assertEqual(packages[:2], [row.model for row in window.pkgs])
        self.assertFalse(window.next_page.isHidden())

    def test_partial_refresh_keeps_inventory_in_name_order_across_pages(self):
        window = self.window
        window.display_limit = 2
        alpha, gamma = (AppImage(name=name, installed=True) for name in ('alpha', 'Gamma'))
        system, user = (FlatpakApplication(id='org.example.Beta', name='Beta', installed=True,
                                          installation=scope, version='1')
                        for scope in ('system', 'user'))
        self.refresh_installed([system, gamma, alpha, user])
        first_row, *_, last_row = window.pkgs_installed
        self.assertIs(first_row.model, alpha)
        self.assertIs(last_row.model, gamma)

        updated_system, updated_user = (FlatpakApplication(id=pkg.id, name=pkg.name, installed=True,
                                                          installation=pkg.installation, version='2')
                                        for pkg in (system, user))
        self.refresh_installed([updated_system, updated_user], pkg_types={FlatpakApplication})

        self.assertEqual('1–2 of 4', window.label_displayed.text())
        self.assertIs(window.pkgs[0], first_row)
        self.assertIs(window.pkgs[1].model, updated_system)
        window.next_page.click()
        self.assertEqual('3–4 of 4', window.label_displayed.text())
        self.assertIs(window.pkgs[0].model, updated_user)
        self.assertIs(window.pkgs[1], last_row)

    def test_partial_refresh_with_no_packages_only_clears_the_requested_type(self):
        window = self.window
        image = AppImage(name='Alpha', installed=True)
        flatpak = FlatpakApplication(id='org.example.Beta', name='Beta', installed=True)
        self.refresh_installed([image, flatpak])

        self.refresh_installed([], pkg_types={FlatpakApplication})

        self.assertEqual([image], [row.model for row in window.matched_packages])
        self.assertEqual(-1, window.combo_filter_type.findData('flatpak'))
        self.refresh_installed([])
        self.assertEqual([], window.pkgs_installed)
        self.assertEqual(0, window.table_apps.rowCount())

    def test_inventory_ordering_preserves_search_relevance_before_pagination(self):
        window = self.window
        window.display_limit = 2
        exact, prefix, substring, other = (AppImage(name=name) for name in ('Beta', 'Beta tool', 'A beta', 'Another'))
        self.search_catalogue('beta', new=[other, substring, prefix, exact])

        self.assertEqual([exact, prefix], [row.model for row in window.pkgs])
        window.next_page.click()
        self.assertEqual([substring, other], [row.model for row in window.pkgs])

    def test_repeated_search_filters_preserve_relevance_and_mixed_result_controls(self):
        window = self.window
        window.display_limit = 2
        exact = SnapApplication(id='beta', name='Beta', installed=True, app=True, verified_publisher=True)
        exact.update = True
        prefix = AppImage(name='Beta tool')
        substring = SnapApplication(id='a-beta', name='A beta', installed=True, app=True)
        other = AppImage(name='Another')
        # A cached inventory of the same size must not make a mixed result look installed.
        self.refresh_installed([exact, substring, AppImage(name='Local', installed=True),
                                AppImage(name='Extra', installed=True)])
        self.search_catalogue('beta', installed=[substring, exact], new=[other, prefix])
        update_column = window.table_apps.COL_NUMBER - 1
        self.assertTrue(window.table_apps.isColumnHidden(update_column))
        window.next_page.click()

        window.check_installed.click()
        self.wait_for_action()
        self.assertEqual('1–2 of 2', window.label_displayed.text())
        self.assertEqual([exact, substring], [row.model for row in window.pkgs])
        self.assertTrue(window.table_apps.isColumnHidden(update_column))

        window.check_verified.click()
        self.wait_for_action()
        self.assertEqual('1–1 of 1', window.label_displayed.text())
        self.assertIs(window.pkgs[0].model, exact)
        window.check_verified.click()
        self.wait_for_action()
        self.filter_name('  A BETA  ')
        self.assertEqual('1–1 of 1', window.label_displayed.text())
        self.assertIs(window.pkgs[0].model, substring)

        self.filter_name('missing')
        self.assertEqual('0', window.label_displayed.text())
        self.assertTrue(window.comp_manager.is_visible(BT_INSTALLED))

        self.filter_name('')
        window.check_installed.click()
        self.wait_for_action()
        self.assertEqual('1–2 of 4', window.label_displayed.text())
        self.assertEqual([exact, prefix], [row.model for row in window.pkgs])
        window.next_page.click()
        self.assertEqual([substring, other], [row.model for row in window.pkgs])

        window.findChild(QPushButton, 'bt_installed').click()
        self.wait_for_action()
        self.assertTrue(window.check_updates.isChecked())
        self.assertEqual('1–1 of 1', window.label_displayed.text())
        window.check_updates.click()
        self.wait_for_action()
        self.assertEqual('1–2 of 4', window.label_displayed.text())
        self.assertEqual(['A beta', 'Beta'], [row.name for row in window.pkgs])
        self.filter_name('missing')
        self.assertEqual('0', window.label_displayed.text())
        self.filter_name('')
        self.assertEqual(['A beta', 'Beta'], [row.name for row in window.pkgs])

    def test_search_only_applies_updates_filter_when_selected(self):
        window = self.window
        updated = FlatpakApplication(id='org.example.Beta', name='Beta', installed=True, update=True)
        current = AppImage(name='Beta tool', installed=True)
        self.search_catalogue('beta', installed=[current, updated])
        self.assertEqual('1–2 of 2', window.label_displayed.text())
        self.assertTrue(window.check_updates.isVisible())
        self.assertFalse(window.check_updates.isChecked())

        self.filter_name('beta')
        self.assertEqual('1–2 of 2', window.label_displayed.text())
        self.assertFalse(window.table_apps.isColumnHidden(window.table_apps.COL_NUMBER - 1))
        window.check_updates.click()
        self.wait_for_action()
        self.assertEqual('1–1 of 1', window.label_displayed.text())
        self.assertIs(window.pkgs[0].model, updated)
        window.check_updates.click()
        self.wait_for_action()
        self.assertEqual([updated, current], [row.model for row in window.pkgs])

    def test_empty_inventory_and_empty_search_keep_navigation_available(self):
        manager = self.window.manager
        components = self.window.comp_manager
        with patch.object(manager, 'read_installed', return_value=SearchResult.empty()) as read, \
                patch.object(manager, 'get_managed_types', return_value={AppImage}):
            self.window.begin_refresh_packages()
            self.wait_for_action()
            read.assert_called_once()
            self.assertTrue(self.window.installed_loaded)
            self.assertEqual(0, self.window.table_apps.rowCount())
            self.assertEqual('0', self.window.label_displayed.text())
            self.assertTrue(components.is_visible(SEARCH_BAR))
            self.assertTrue(components.is_visible(BT_REFRESH))

            with patch.object(manager, 'search', return_value=SearchResult.empty()) as search:
                self.window.search_bar.set_text('missing')
                self.window.search_bar.search_button.click()
                self.wait_for_action()
                search.assert_called_once_with(words='missing', disk_loader=None, limit=-1)

            self.assertEqual(0, self.window.table_apps.rowCount())
            self.assertTrue(components.is_visible(SEARCH_BAR))
            self.assertTrue(components.is_visible(BT_INSTALLED))
            self.assertIsNone(self.window.findChild(QWidget, 'suggestions'))
            self.assertIsNone(self.window.findChild(QWidget, 'combo_categories'))

            self.window._begin_loading_installed()
            self.wait_for_action()
            self.assertTrue(components.is_visible(BT_REFRESH))
            read.assert_called_once()

    def test_manager_filter_and_runtime_filter(self):
        window = self.window
        packages = [
            AppImage(name='Local image', installed=True),
            FlatpakApplication(id='org.example.App', name='Flatpak app', installed=True),
            SnapApplication(id='snap', name='Snap app', installed=True, app=True),
            BinApplication('/usr/bin/demo', {'version': '1'}, False, window.i18n),
            DebGetApplication('sample-deb', None, ('1', 'installed'), 'github', None, {}),
        ]
        runtime = FlatpakApplication(id='org.example.Runtime', name='Runtime', installed=True, runtime=True)
        window.update_pkgs(packages + [runtime], as_installed=True)

        combo = window.combo_filter_type
        for pkg in packages:
            with self.subTest(manager=pkg.get_type()):
                index = combo.findData(pkg.get_type())
                self.assertGreaterEqual(index, 0)
                combo.setCurrentIndex(index)
                combo.activated[int].emit(index)
                self.wait_for_action()
                self.assertEqual([pkg], [row.model for row in window.pkgs])

        index = combo.findData('flatpak')
        combo.setCurrentIndex(index)
        combo.activated[int].emit(index)
        self.wait_for_action()
        window.check_apps.setChecked(False)
        self.wait_for_action()
        self.assertEqual({packages[1].id, runtime.id}, {row.model.id for row in window.pkgs})

    def test_legacy_core_config_preserves_active_values(self):
        with TemporaryDirectory() as directory:
            config = CoreConfigManager()
            config.file_path = str(Path(directory) / 'config.yml')
            Path(config.file_path).write_text('suggestions: false\nboot:\n  load_apps: false\n'
                                              'ui:\n  table:\n    max_displayed: 11\n')
            loaded = config.get_config()

        self.assertFalse(loaded['boot']['load_apps'])
        self.assertEqual(11, loaded['ui']['table']['max_displayed'])
        self.assertNotIn('suggestions', config.get_default_config())

    def test_debget_check_status_precedes_the_description_in_narrow_cells(self):
        long_summary = 'Detailed package summary. ' * 14
        recipe = catalogue.Recipe('demo', '99-local', '', {'SUMMARY': long_summary})
        locales = Path(catalogue.__file__).parent / 'resources/locale'
        table = QTableWidget(1, 1)
        table.setFixedSize(196, 74)
        table.setColumnWidth(0, 144)
        table.show()
        self.addCleanup(table.close)
        for language in ('en', 'ru'):
            i18n = get_locale_keys(language, str(locales))[1]
            manager = DebGetManager(SimpleNamespace(i18n=i18n, logger=logging.getLogger(__name__)))
            for candidate, key in (({}, 'debget.update_unverified'), ({'debget:demo': '2'}, 'debget.stale')):
                with self.subTest(language=language, key=key), \
                        patch.object(catalogue, 'read_catalogue', return_value={'demo': [recipe]}), \
                        patch.object(catalogue, 'machine', return_value=('amd64', 'jammy', 'ubuntu')):
                    manager._set_snapshot({'debget': {'demo': ('1', 'installed', 'github')},
                                           'stale': ['debget:demo'], 'updates': candidate})
                    app, = manager._apps(read_launch=False)
                    row = SimpleNamespace(model=app, table_index=0)
                    for screen_width in (620, 800):
                        PackagesTable._set_col_description(table, 0, row, screen_width)
                        self.qt.processEvents()
                        cell = table.cellWidget(0, 0)
                        if screen_width == 800:
                            self.assertEqual(cell.text(), i18n[key])
                        else:
                            self.assertTrue(cell.text().startswith(i18n[key].split()[0]))
                        self.assertTrue(cell.toolTip().startswith('<p>' + i18n[key] + '<br>'))
                        self.assertLessEqual(cell.sizeHint().width(), table.columnWidth(0))
                        self.assertFalse(table.horizontalScrollBar().isVisible())
