import logging
from copy import copy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PyQt5.QtCore import QEvent, QItemSelectionModel, QObject, QPoint, QRect, QSize, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QHelpEvent, QIcon, QPainter, QPixmap
from PyQt5.QtTest import QSignalSpy, QTest
from PyQt5.QtWidgets import QApplication, QComboBox, QLabel, QMenu, QPushButton, QScrollArea, QStyle, QStyleOptionButton, \
    QStyleOptionViewItem, QToolButton, QToolTip, QWidget

from dylathleen.api.abstract.controller import InventoryState, SearchResult, TransactionResult
from dylathleen.api.abstract.model import CustomSoftwareAction, DependencyLink
from dylathleen.api.progress import Outcome, QueueProgress
from dylathleen.context import apply_style_sheet, set_theme
from dylathleen.daemon.client import UpgradeCancelled
from dylathleen.gems.appimage.model import AppImage
from dylathleen.gems.bin.model import BinApplication
from dylathleen.gems.debget import catalogue
from dylathleen.gems.debget.controller import DebGetManager
from dylathleen.gems.debget.model import DebGetApplication
from dylathleen.gems.flatpak.model import FlatpakApplication
from dylathleen.gems.snap.model import SnapApplication
from dylathleen.view.core.config import CoreConfigManager
from dylathleen.view.qt import qt_utils
from dylathleen.view.qt.apps_table import PackagesTable
from dylathleen.view.qt.inspector import WrappedLabel
from dylathleen.view.qt.package_actions import select_uninstall_targets
from dylathleen.view.qt.workspace_style import WORKSPACE_PALETTES, apply_workspace_style
from dylathleen.view.qt.package_table_delegate import ElidedLabel
from dylathleen.view.qt.package_table_model import PackageColumn, PackageTableModel
from dylathleen.view.qt.runtime_usage import RuntimeUsage
from dylathleen.view.qt.view_model import PackageView, package_view_key
from dylathleen.view.qt.window import BT_INSTALLED, BT_REFRESH, SEARCH_BAR
from dylathleen.view.util.translation import get_locale_keys
from tests.view.package_window import PackageWindowTest


class PackageListTest(PackageWindowTest):
    def test_appimage_publisher_and_description_match_in_table_and_inspector(self):
        panel = self.full_view()
        table = self.window.table_apps
        app = AppImage(name='Demo', installed=True, version='1', i18n=self.window.i18n,
                       update_source={'kind': 'github_releases', 'location': 'studio/demo', 'repository_id': 7})
        app.project_description = app.update_source, 'A drawing application'
        self.refresh_installed([app])
        table.selectRow(0)
        labels = [label.text() for label in panel.widget().findChildren(WrappedLabel)]
        for column, expected in ((PackageColumn.PUBLISHER, 'studio'), (PackageColumn.DESCRIPTION, app.description)):
            self.assertEqual(expected, table.model().index(0, column).data())
            self.assertIn(expected, labels)
        self.assertFalse(app.is_trustable())

    def test_late_bin_description_reaches_the_table_and_active_inspector(self):
        panel = self.full_view()
        table = self.window.table_apps
        app = BinApplication('/opt/tool', {'version': '1'}, True, self.window.i18n)
        app.description_pending = True
        self.refresh_installed([app])
        self.wait_for_table_layout()
        self.assertEqual(1, table.model().rowCount())
        table.setCurrentIndex(table.model().index(0, PackageColumn.NAME))
        self.assertIs(app, panel.active.model)
        self.assertFalse(table.model().index(0, PackageColumn.DESCRIPTION).data())
        app.description = 'Edit files from a terminal'
        app.description_pending = False
        for _ in range(50):
            QTest.qWait(20)
            if app.description in [label.text() for label in panel.widget().findChildren(WrappedLabel)]:
                break
        self.assertIn(app.description, [label.text() for label in panel.widget().findChildren(WrappedLabel)])
        self.assertEqual(app.description, table.model().index(0, PackageColumn.DESCRIPTION).data())
        self.assertIsNone(app.update_issue)

    def test_batch_removal_confirms_only_selected_removable_apps_and_preserves_other_marks(self):
        window, table = self.window, self.window.table_apps
        panel = self.full_view()
        alpha, beta, outside = [
            FlatpakApplication(id='org.example.' + name, name=name, installed=True, version='1', update=True)
            for name in ('Alpha', 'Beta', 'Outside')
        ]
        runtime = FlatpakApplication(id='org.example.Runtime', name='Runtime', installed=True, runtime=True)
        self.assertEqual((), select_uninstall_targets([SimpleNamespace(model=runtime)]))
        self.refresh_installed([alpha, beta, outside])
        rows = {row.model.name: row for row in window.pkgs}
        rows['Outside'].update_checked = True
        table.clearSelection()
        for name in ('Alpha', 'Beta'):
            index = table.model().index(table.model().row_for(rows[name]), PackageColumn.NAME)
            table.selectionModel().select(index, QItemSelectionModel.Select | QItemSelectionModel.Rows)
        button = panel.findChild(QPushButton, 'batch_uninstall')
        self.assertIn('2', button.text())

        with patch.object(window.manager, 'requires_root', return_value=False), \
                patch.object(window.manager, 'uninstall', side_effect=lambda pkg, *args:
                             TransactionResult(True, None, [pkg])) as uninstall, \
                patch.object(window, 'begin_refresh_packages'), patch('dylathleen.view.qt.window.notify_tray'):
            button.click()
            for _ in range(50):
                if window._upgrade_confirmation is not None:
                    break
                QTest.qWait(20)
            confirmation = window._upgrade_confirmation
            self.assertIsNotNone(confirmation)
            labels = {label.text() for label in confirmation.findChildren(QLabel)}
            self.assertTrue({'Alpha', 'Beta'} <= labels)
            self.assertFalse({'Outside', 'Runtime'} & labels)
            uninstall.assert_not_called()
            confirmation.findChild(QPushButton, 'ok').click()
            self.assertTrue(window.thread_uninstall_selected.wait(3000))
            self.qt.processEvents()
        self.assertEqual({'Alpha', 'Beta'}, {call.args[0].name for call in uninstall.call_args_list})
        self.assertEqual(2, uninstall.call_count)
        self.assertTrue(rows['Outside'].update_checked)

    def test_full_view_keeps_both_versions_and_long_names_inside_the_inspector(self):
        window = self.window
        panel = self.full_view()
        window.resize(900, 410)
        self.assertTrue(window.view_actions['full'].isChecked())
        self.assertGreaterEqual(window.table_apps.width(), window.table_apps.MIN_FULL_WIDTH)
        pkg = FlatpakApplication(id='org.example.Editor', name='Editor ' + 'W' * 110, installed=True,
                                 version='1.' + 'x' * 230, latest_version='2.' + 'y' * 280, update=True,
                                 description='first line\n' + 'Long description. ' * 45)
        self.refresh_installed([pkg])
        self.wait_for_table_layout()
        geometry = window.size(), window.table_apps.size(), panel.geometry()
        window.table_apps.selectRow(0)
        for theme in WORKSPACE_PALETTES:
            apply_workspace_style(window, theme)
            QTest.qWait(30)
            self.assertEqual(geometry, (window.size(), window.table_apps.size(), panel.geometry()))
            self.assertEqual(320, panel.width())
            self.assertGreater(panel.verticalScrollBar().maximum(), 0)
            self.assertEqual(0, panel.horizontalScrollBar().maximum())
            labels = panel.widget().findChildren(WrappedLabel)
            self.assertIn(pkg.name, [label.text() for label in labels])
            versions = panel.widget().findChildren(WrappedLabel, 'inspector_version')
            self.assertEqual([pkg.version, pkg.latest_version], [label.text() for label in versions])
            self.assertEqual(['outdated', 'current'], [label.property('detail') for label in versions])
            for label in labels:
                self.assertGreaterEqual(label.height(), label.heightForWidth(label.width()) - 1, label.text()[:24])
                self.assertTrue(label.parentWidget().rect().contains(label.geometry()))
            for label in versions:
                self.assertEqual(WORKSPACE_PALETTES[theme][label.property('detail')],
                                 label.palette().windowText().color().name())
        window.table_apps.clearSelection()
        QTest.qWait(30)
        self.assertIsNone(panel.active)
        self.assertEqual(geometry, (window.size(), window.table_apps.size(), panel.geometry()))
        window._on_work_area_changed(QRect(0, 0, 1024, 720))
        self.assertTrue(window.view_actions['normal'].isChecked())
        self.assertTrue(panel.isHidden())
        self.assertLessEqual(window.frameGeometry().width(), 1024)

    def test_full_view_fits_runtime_with_unknown_usage_and_pin(self):
        window = self.window
        panel = self.full_view()
        window.resize(window.minimumSizeHint().width(), 480)
        runtime = FlatpakApplication(id='org.example.Platform', name='Platform', installed=True, runtime=True,
                                     update=True, ref='runtime/org.example.Platform/x86_64/stable')
        self.refresh_installed([runtime])
        self.wait_for_fitted_columns()
        window.table_apps.selectRow(0)
        labels = [label.text() for label in panel.widget().findChildren(WrappedLabel)]
        for key in ('flatpak.pin.unknown', 'flatpak.runtime.unknown'):
            self.assertIn(window.i18n[key], labels)
            self.assertTrue(any(label.toolTip() == window.i18n[key]
                                for label in window.table_apps.findChildren(ElidedLabel)))

    def test_inspector_shortcuts_reset_catalogue_and_filters_but_keep_marks(self):
        window = self.window
        panel = self.full_view()
        window.display_limit = 1
        user, system = (FlatpakApplication(id='org.example.App', name='App', installation=scope,
                                          installed=True, update=True) for scope in ('user', 'system'))
        image = AppImage(name='Other', installed=True, install_id='other', i18n=window.i18n)
        self.refresh_installed([user, system, image])
        self.update_toggle().click()
        self.assertIsNone(panel.active)
        self.search_catalogue('catalogue', new=[AppImage(name='Catalog', catalogue_id='catalog')])
        self.filter_name('missing')
        self.assertEqual('3', panel.summary.count('any', 'installed'))
        self.assertEqual('2 ?', panel.summary.count('flatpak', 'updates'))
        window.inspector.widget().findChild(QPushButton, 'flatpak_updates').click()
        self.assertFalse(window.search_performed)
        self.assertEqual('flatpak', window.type_filter)
        self.assertTrue(window.filter_updates)
        self.assertFalse(window.filter_only_apps)
        self.assertEqual([system, user], [p.model for p in window.matched_packages])
        self.assertFalse(window.pkgs[0].update_checked)
        window.table_apps.selectRow(0)
        self.assertIs(panel.active.model, system)
        window.next_page.click()
        self.assertIsNone(panel.active)
        panel.widget().findChild(QPushButton, 'any_installed').click()
        self.assertEqual('any', window.type_filter)
        self.assertFalse(window.filter_updates)
        self.assertEqual(3, len(window.matched_packages))
        self.assertIs(panel.active.model, system)
        self.assertFalse(panel.active.update_checked)
        self.filter_name('other')
        self.assertIsNone(panel.active)
        self.filter_name('')
        self.assertIs(panel.active.model, system)
        self.refresh_installed([user], {FlatpakApplication})
        self.assertIsNone(panel.active)
        self.assertEqual('1', panel.summary.count('flatpak', 'installed'))

    def test_installed_application_count_excludes_runtimes_but_updates_include_them(self):
        window = self.window
        panel = self.full_view()
        app = FlatpakApplication(id='org.app', name='Application', installed=True)
        runtime = FlatpakApplication(id='org.platform', name='Platform', installed=True, runtime=True, update=True)
        self.refresh_installed([app, runtime])
        for backend in ('any', 'flatpak'):
            self.assertEqual('1', panel.summary.count(backend, 'installed'))
            panel.widget().findChild(QPushButton, backend + '_installed').click()
            self.assertTrue(window.check_apps.isChecked())
            self.assertEqual([app], [row.model for row in window.matched_packages])
            panel.widget().findChild(QPushButton, backend + '_updates').click()
            self.assertFalse(window.check_apps.isChecked())
            self.assertEqual([runtime], [row.model for row in window.matched_packages])

    def test_inspector_check_quality_and_same_build_version(self):
        window = self.window
        panel = self.full_view()
        pkg = FlatpakApplication(id='org.example.App', name='App', installed=True, version='1.0')
        result = SearchResult([pkg], None, 1)
        result.inventory_states = {FlatpakApplication: InventoryState.CHECKED}

        def refresh():
            with patch.object(window.manager, 'read_installed', return_value=result):
                window.begin_refresh_packages()
                self.wait_for_action()

        refresh()
        last = panel.summary.last_check
        self.assertIsNotNone(last)
        self.assertEqual('0', panel.summary.count('any', 'updates'))
        window.table_apps.selectRow(0)
        self.assertEqual('current', panel.widget().findChild(QLabel, 'inspector_version').property('detail'))
        result.installed = None
        result.inventory_states[FlatpakApplication] = InventoryState.FAILED
        refresh()
        self.assertEqual(last, panel.summary.last_check)
        self.assertEqual('0 ?', panel.summary.count('any', 'updates'))
        self.assertEqual('0 ?', panel.summary.count('flatpak', 'updates'))
        self.assertEqual('1 ?', panel.summary.count('any', 'installed'))
        self.assertEqual('uncertain', panel.widget().findChild(QLabel, 'inspector_version').property('detail'))
        pkg.update = True
        pkg.latest_version = pkg.version
        pkg.commit, pkg.target_commit = 'old', 'new'
        self.refresh_installed([pkg])
        versions = panel.widget().findChildren(QLabel, 'inspector_version')
        self.assertEqual(['1.0', window.i18n['inspector.build']], [label.text() for label in versions])
        self.search_catalogue('catalogue', new=[AppImage(name='New', version='3', catalogue_id='new')])
        window.table_apps.selectRow(0)
        self.assertEqual('body', panel.widget().findChild(QLabel, 'inspector_version').property('detail'))

    def test_view_caption_and_visible_trash_bounds(self):
        class UnclippedCaption(QWidget):
            def __init__(self, button, bounds, background):
                super().__init__(button.parentWidget())
                self.resize(button.size())
                self.setFont(button.font())
                self.bounds = bounds
                self.background = background
                self.text = button.text()
                self.color = button.palette().buttonText().color()

            def paintEvent(self, event):
                painter = QPainter(self)
                painter.fillRect(self.rect(), self.background)
                painter.setPen(self.color)
                painter.drawText(self.bounds, Qt.AlignLeft | Qt.AlignVCenter | Qt.TextDontClip, self.text)

        w = self.window
        self.refresh_installed([FlatpakApplication(id='editor', name='Editor', installed=True, version='1')])
        w.resize(980, 530)
        button = w.table_apps.findChild(QToolButton, 'bt_uninstall')
        view = w.view_button
        for theme in WORKSPACE_PALETTES:
            apply_workspace_style(w, theme)
            for caption in ('Вид', 'View', 'Wide view WWW'):
                view.setText(caption)
                QTest.qWait(20)
                option = QStyleOptionButton()
                view.initStyleOption(option)
                content = view._label_rect(option)
                self.assertTrue(option.features & QStyleOptionButton.HasMenu)
                self.assertGreaterEqual(content.width(), view.iconSize().width() + 6 +
                                        view.fontMetrics().horizontalAdvance(caption))
                self.assertGreaterEqual(view.width() - content.right() - 1, 12 + 7)
                # The last stroke must be present before the separate chevron area.
                image = view.grab().toImage()
                scale = image.devicePixelRatio()
                bg = image.pixelColor(round(content.left() * scale), round(content.center().y() * scale))
                x = content.x() + (content.width() - view._label_width()) // 2 + view.iconSize().width() + view.GAP
                bounds = QRect(x, content.y(), view.width() - x, content.height())
                # QWidget uses the same subpixel text rendering as the button.
                reference = UnclippedCaption(view, bounds, bg)
                reference_image = reference.grab().toImage()
                reference.deleteLater()

                def last_stroke(rendered, limit):
                    return max(x for x in range(round(content.center().x() * scale), limit)
                               for y in range(round(2 * scale), round((view.height() - 2) * scale))
                               if abs(rendered.pixelColor(x, y).lightness() - bg.lightness()) > 40)

                self.assertEqual(last_stroke(reference_image, reference_image.width()),
                                 last_stroke(image, round(content.right() * scale)))
            image = button.grab().toImage()
            pixels = [(x, y) for x in range(image.width()) for y in range(image.height())
                      if image.pixelColor(x, y).red() - image.pixelColor(x, y).green() > 35]
            self.assertTrue(pixels)
            for axis, extent in zip(zip(*pixels), (image.width(), image.height())):
                error = abs(max(axis) + min(axis) + 1 - extent)
                self.assertLessEqual(error, 0 if image.devicePixelRatio() == 1 else 1)

    def test_workspace_wraps_commands_and_keeps_window_geometry_during_refresh(self):
        window = self.window
        self.addCleanup(apply_style_sheet, self.qt, self.qt.styleSheet())
        set_theme('light', self.qt, logging.getLogger(__name__))
        translation = get_locale_keys('ru')[1]
        refresh = window.findChild(QPushButton, 'bt_refresh')
        window.installed_button.setText(translation['manage_window.bt.installed.text'])
        refresh.setText(translation['manage_window.bt.refresh.text'])
        window.bt_upgrade.setText(translation['manage_window.bt.upgrade.text'])
        window.input_name.set_placeholder(translation['manage_window.name_filter.placeholder'])
        window.search_bar.set_placeholder(translation['manage_window.catalogue_search'])
        window.findChild(QLabel, 'workspace_heading').setText(translation['manage_window.workspace.heading'])
        window.view_button.setText(translation['manage_window.view'])

        packages = [
            AppImage(name='Local image', installed=True, install_id='local', i18n=window.i18n),
            FlatpakApplication(id='org.example.Editor', name='Editor', installed=True, update=True, version='1'),
        ]
        window.resize(1280, 620)
        QTest.qWait(20)
        heading = window.findChild(ElidedLabel, 'workspace_heading')
        self.assertEqual(heading.text(), heading.displayed_text())
        search, view = window.search_bar, window.view_button
        self.assertEqual(search.mapTo(window, search.rect().center()).y(),
                         view.mapTo(window, view.rect().center()).y())
        self.assertLess(search.mapTo(window, search.rect().topRight()).x(),
                        view.mapTo(window, view.rect().topLeft()).x())
        self.refresh_installed(packages)
        self.assertTrue(window.navigator.isAncestorOf(window.installed_button))
        self.assertTrue(window.workspace.isAncestorOf(window.pager))
        self.assertTrue(window.operation_area.isAncestorOf(window.operation_progress))
        # A filter and an action share a row at a wide size. At a narrow size the action group wraps.
        wide_offset = refresh.mapTo(window, refresh.rect().center()).y() - window.input_name.mapTo(
            window, window.input_name.rect().center()).y()
        for size in (QSize(640, 420), QSize(window.minimumSizeHint().width(), 420)):
            with self.subTest(size=size):
                window.resize(size)
                QTest.qWait(20)
                # Each search field keeps its whole placeholder instead of sharing the deficit with the heading.
                for search in (window.input_name, window.search_bar):
                    self.assertGreaterEqual(search.width(), search.sizeHint().width())
                    field = search.inp_search
                    self.assertGreaterEqual(field.contentsRect().width(),
                                            field.fontMetrics().horizontalAdvance(field.placeholderText()))

        # The heading yields its width and elides in the narrowest window the layout allows.
        self.assertNotEqual(heading.text(), heading.displayed_text())
        window.resize(640, 420)
        QTest.qWait(20)
        narrow_offset = refresh.mapTo(window, refresh.rect().center()).y() - window.input_name.mapTo(
            window, window.input_name.rect().center()).y()
        self.assertGreater(narrow_offset, wide_offset + refresh.height() // 2)

        for button in (window.installed_button, refresh, window.bt_upgrade, window.view_button):
            option = QStyleOptionButton()
            button.initStyleOption(option)
            content = button.style().subElementRect(QStyle.SE_PushButtonContents, option, button)
            extent = button.fontMetrics().horizontalAdvance(button.text())
            if not button.icon().isNull():
                extent += button.iconSize().width() + 4
            self.assertGreaterEqual(content.width(), extent)
            self.assertTrue(button.parentWidget().rect().contains(button.geometry()))

        geometry = window.geometry()
        self.refresh_installed(packages)
        self.assertEqual(window.geometry(), geometry)
        window._begin_action('Test operation')
        self.qt.processEvents()
        self.assertTrue(window.operation_progress.isVisible())
        self.assertGreater(window.operation_area.y(), window.table_container.y())
        window._finish_action()

    def test_launch_screen_is_selected_before_saved_geometry_is_fitted(self):
        window = self.window
        left = QRect(0, 0, 1280, 800)
        middle = QRect(1280, 25, 1550, 900)
        target = Mock()
        target.geometry.return_value = middle
        target.availableGeometry.return_value = middle.adjusted(0, 0, 0, -25)
        handle = Mock()
        launch_point = middle.center()
        window._launch_position = launch_point

        def restore_saved_size(widget):
            widget.move(left.topLeft() + QPoint(40, 40))
            widget.resize(1020, 650)
            return True

        with (patch.object(QApplication, 'screenAt', return_value=target) as screen_at,
              patch.object(window, 'windowHandle', return_value=handle),
              patch('dylathleen.view.qt.window.qt_utils.restore_window_geometry', side_effect=restore_saved_size)):
            window._place_on_launch_screen()

        screen_at.assert_called_once_with(launch_point)
        handle.setScreen.assert_called_once_with(target)
        self.assertEqual(QSize(1020, 650), window.size())
        self.assertTrue(target.availableGeometry().contains(window.frameGeometry()))

    def test_launch_ignores_intermediate_screens_until_exposed_then_allows_moves(self):
        class Handle(QObject):
            screenChanged = pyqtSignal(object)
            isExposed = Mock(return_value=False)

        window = self.window
        handle = Handle()
        screens = []
        for x in (0, 1280, 2560):
            screen = Mock()
            screen.geometry.return_value = screen.availableGeometry.return_value = QRect(x, 0, 1280, 800)
            screens.append(screen)
        left, middle, right = screens
        handle.screen = Mock(return_value=middle)
        with (patch.object(QApplication, 'screenAt', return_value=middle),
              patch.object(window, 'windowHandle', return_value=handle),
              patch.object(qt_utils, 'restore_window_geometry', return_value=False)):
            window._place_on_launch_screen()
            frame = window.frameGeometry()
            self.assertTrue(middle.availableGeometry().contains(frame))
            handle.screenChanged.emit(left)
            QApplication.sendEvent(handle, QEvent(QEvent.Expose))
            handle.screenChanged.emit(right)
            self.assertEqual(frame, window.frameGeometry())
            self.assertIs(middle, window._screen)

            handle.isExposed.return_value = True
            QApplication.sendEvent(handle, QEvent(QEvent.Expose))
            handle.screenChanged.emit(right)
            self.assertIs(right, window._screen)
            self.assertTrue(right.availableGeometry().contains(window.frameGeometry()))

    def test_workspace_themes_keep_the_live_package_selection_and_geometry(self):
        window = self.window
        table = window.table_apps
        self.addCleanup(apply_style_sheet, self.qt, self.qt.styleSheet())
        self.refresh_installed([
            AppImage(name='Local image', installed=True, install_id='local', i18n=window.i18n),
            FlatpakApplication(id='org.example.Editor', name='Editor', installed=True, version='1'),
        ])
        self.assertTrue(window.navigator.isAncestorOf(window.type_navigator))
        window.resize(800, 600)
        index = table.model().index(0, PackageColumn.NAME)
        table.setCurrentIndex(index)
        geometry = window.geometry()
        window.show_settings()
        page = window.current_page
        themes = page.forms['appearance'].findChild(QComboBox, 'theme')
        for label, color in (('Dark', '#242a32'), ('Dracula', '#21222c'), ('Light', '#f4f6f8')):
            with self.subTest(theme=label):
                themes.setCurrentIndex(themes.findData('workspace-' + label.lower()))
                self.assertEqual(color, window.workspace.grab().toImage().pixelColor(1, 1).name())
                self.assertEqual(geometry, window.geometry())
                self.assertEqual(index, table.currentIndex())
        page.cancel()
        self.wait_for_fitted_columns()
        self.assertEqual(geometry, window.geometry())
        self.assertEqual(index, table.currentIndex())

    def test_view_mode_preserves_filter_page_focus_and_package_actions(self):
        window = self.window
        self.qt.setActiveWindow(window)
        window.resize(760, 550)
        window.display_limit = 1
        apps = [FlatpakApplication(id=f'org.example.{name}', name=name, installed=True, update=True, version='1')
                for name in ('Editor', 'Viewer')]
        local = AppImage(name='Local image', installed=True, install_id='local')
        self.refresh_installed([*apps, local])
        selected_type = self.select_type('flatpak')
        table = window.table_apps
        window.next_page.click()
        active = table.model().index(0, PackageColumn.NAME)
        table.setCurrentIndex(active)
        self.update_toggle().click()
        self.assertFalse(window.pkgs[0].update_checked)
        types = window.type_navigator
        types.setFocus()
        normal, compact, _ = window.view_button.menu().actions()
        geometry = window.geometry()
        nav_width = window.navigator.width()
        compact.trigger()
        self.qt.processEvents()

        self.assertTrue(compact.isChecked())
        self.assertEqual(52, window.navigator.width())
        self.assertEqual(geometry, window.geometry())
        self.assertEqual(1, window.page_index)
        self.assertIs(apps[1], window.pkgs[0].model)
        self.assertEqual(active, table.currentIndex())
        self.assertFalse(window.pkgs[0].update_checked)
        self.assertIs(selected_type, types.currentItem())
        self.assertEqual('Flatpak', selected_type.data(Qt.AccessibleTextRole))
        self.assertTrue(types.hasFocus())
        self.assertEqual('', window.installed_button.text())
        self.assertEqual('Installed', window.installed_button.accessibleName())
        normal.trigger()
        self.assertEqual(nav_width, window.navigator.width())
        self.assertEqual('Installed', window.installed_button.text())

        new = SnapApplication(id='editor', name='Editor online', app=True)
        self.search_catalogue('editor', installed=[apps[0]], new=[new])
        window.next_page.click()
        active = table.model().index(0, PackageColumn.NAME)
        table.setCurrentIndex(active)
        compact.trigger()
        self.qt.processEvents()
        self.assertTrue(window.search_performed)
        self.assertEqual('editor', window.search_bar.text())
        self.assertEqual(1, window.page_index)
        self.assertIs(new, window.pkgs[0].model)
        self.assertEqual(active, table.currentIndex())
        self.assertTrue(window.installed_button.isEnabled())
        window.installed_button.click()
        self.wait_for_action()
        self.assertTrue(window.installed_button.isChecked())
        self.assertEqual(52, window.navigator.width())

    def test_preview_remembers_explicit_view_mode_and_geometry_in_its_profile(self):
        first = self.window
        with TemporaryDirectory() as directory, patch.object(
            qt_utils, 'get_profile', return_value=SimpleNamespace(preview=True, config_dir=Path(directory))
        ):
            _, compact, _ = first.view_button.menu().actions()
            compact.trigger()
            first.resize(740, 480)
            first.close()
            saved = qt_utils.window_settings()
            self.assertEqual('compact', saved.value(first.VIEW_MODE_KEY))
            self.assertIsNotNone(saved.value(first.objectName()))
            second = type(first)(first.i18n, first.icon_cache, first.manager, first.config, first.context,
                                 first.http_client, first.logger, first.icon_app)
            with patch.object(second.thread_warnings, 'start'):
                second.show()
            try:
                normal, compact, _ = second.view_button.menu().actions()
                self.assertTrue(compact.isChecked())
                self.assertEqual(52, second.navigator.width())
                self.assertEqual(QSize(740, 480), second.size())
                normal.trigger()
                self.assertEqual('normal', saved.value(first.VIEW_MODE_KEY))
            finally:
                second.close()

    def test_work_area_changes_fit_the_frame_without_switching_views(self):
        window = self.window
        window.view_button.menu().actions()[1].trigger()
        window.resize(1020, 660)
        window.move(1350, 80)
        other = Mock()
        area = QRect(1280, 25, 800, 570)
        other.availableGeometry.return_value = area
        window._on_screen_changed(other)
        self.assertTrue(area.contains(window.frameGeometry()))
        self.assertEqual(52, window.navigator.width())
        other.availableGeometryChanged.connect.assert_called_once_with(window._on_work_area_changed)

        reduced = area.adjusted(0, 0, -80, -70)
        window._on_work_area_changed(reduced)
        self.assertTrue(reduced.contains(window.frameGeometry()))
        self.assertTrue(window.view_button.menu().actions()[1].isChecked())

    def test_updates_and_actions_fit_when_long_unfiltered_rows_enter_the_table(self):
        window = self.window
        table = window.table_apps
        self.addCleanup(apply_style_sheet, self.qt, self.qt.styleSheet())
        set_theme('light', self.qt, logging.getLogger(__name__))
        window.resize(1550, 850)
        updated = FlatpakApplication(id='org.example.Editor', name='Editor', installed=True, update=True,
                                     version='0.22~ubuntu22.04', latest_version='0.23~ubuntu22.04')
        summary = ('Long description from the catalogue. ' * 14).rstrip()
        description = summary + '\nFull catalogue details & notes.'
        others = [AppImage(name='Long package name from the installed list ' + str(row), installed=True,
                           install_id=str(row), version='0.30.0-build20261211-linux-x86_64-testing-' + str(row),
                           author='Publisher with a long name from the backend catalogue',
                           description=description, i18n=window.i18n)
                  for row in range(32)]
        self.refresh_installed([updated, *others])
        self.assertTrue(window.check_updates.isChecked())
        self.qt.processEvents()
        wide_description = table.columnWidth(PackageColumn.DESCRIPTION)
        self.assertEqual(0, table.horizontalScrollBar().maximum())

        QTest.mouseClick(window.check_updates, Qt.LeftButton)
        self.wait_for_action()
        for width in (1550, 1050, 800):
            with self.subTest(width=width):
                window.resize(width, 650)
                self.wait_for_fitted_columns()
                self.assertEqual(len(others) + 1, table.model().rowCount())
                self.assertEqual(0, table.horizontalScrollBar().maximum(),
                                 (table.viewport().width(), table.horizontalHeader().length()))
                self.assertEqual(table.viewport().width(), table.horizontalHeader().length())
                self.assertEqual(Qt.ElideRight, table.horizontalHeader().textElideMode())
                self.assertLess(table.columnWidth(PackageColumn.DESCRIPTION), wide_description)
                row = table.model().row_for(next(pkg for pkg in window.pkgs if pkg.model is updated))
                for column in (PackageColumn.INSTALLATION, PackageColumn.ACTIONS, PackageColumn.UPDATES):
                    index = table.model().index(row, column)
                    self.assertLess(table.visualRect(index).right(), table.viewport().width())
                    editor = table.indexWidget(index)
                    for button in editor.findChildren(QToolButton):
                        self.assertTrue(editor.rect().contains(button.geometry()),
                                        (column, editor.rect(), button.objectName(), button.geometry()))

        row = table.model().row_for(next(pkg for pkg in window.pkgs if pkg.model is others[0]))
        index = table.model().index(row, PackageColumn.DESCRIPTION)
        table.scrollTo(index)
        option = table.viewOptions()
        option.rect = table.visualRect(index)
        table.itemDelegate().initStyleOption(option, index)
        self.assertEqual(summary, option.text)
        self.assertGreater(option.fontMetrics.horizontalAdvance(summary), option.rect.width())
        self.assertFalse(option.features & QStyleOptionViewItem.WrapText)
        self.assertEqual(Qt.ElideRight, option.textElideMode)

        point = option.rect.center()
        self.addCleanup(QToolTip.hideText)
        self.qt.sendEvent(table.viewport(), QHelpEvent(QHelpEvent.ToolTip, point,
                                                      table.viewport().mapToGlobal(point)))
        self.assertEqual(f'<p>{summary}<br>Full catalogue details &amp; notes.</p>', QToolTip.text())

    def test_direct_navigation_dispatch_and_busy_visibility(self):
        window = self.window
        action = CustomSoftwareAction('cancel', 'cancel', None, 'fixture', requires_root=False)
        window.custom_actions = [action]
        self.refresh_installed([])
        self.assertIsNone(window.navigator.findChild(QPushButton, 'application_menu'))
        about = window.about_button
        self.assertIsNone(window.navigator.findChild(QPushButton, 'themes'))
        self.assertEqual(['backend_button', 'settings', 'about'],
                         [b.objectName() for b in window._navigator_buttons[1:]])
        self.assertIsNone(about.menu())
        self.assertEqual('Extended', window.view_actions['full'].text())
        self.full_view()
        for mode, view in window.view_actions.items():
            view.trigger()
            self.assertFalse(view.icon().isNull())
            self.assertEqual(view.icon().cacheKey(), window.view_button.icon().cacheKey())
        window.view_actions['normal'].trigger()
        backend = window.navigator.findChild(QPushButton, 'backend_button')
        self.assertTrue(backend.isVisible())
        self.assertTrue(about.isVisible())

        with patch.object(window.manager, 'gen_custom_actions', return_value=iter([action])), \
                patch.object(window, 'begin_execute_custom_action') as execute:
            backend.click()
            page = window.current_page
            next(iter(page.links.values())).click()
            command = page.stack.currentWidget().findChildren(QPushButton)[1]
            QTest.keyClick(command, Qt.Key_Space)
            execute.assert_called_once_with(None, action)
            page.back()
            self.assertIs(page.stack.currentWidget(), page.index)
            page.back()
        self.assertIsNone(window.current_page)
        window._set_lower_buttons_visible(False)
        self.assertFalse(about.isVisible())
        window.custom_actions = []
        window._set_lower_buttons_visible(True)
        self.assertTrue(about.isVisible())
        self.assertFalse(backend.isVisible())

    def test_package_keys_distinguish_backend_installations_and_variants(self):
        i18n = self.window.i18n
        bin_user = BinApplication('/usr/bin/same', {'version': '1'}, False, i18n)
        bin_system = BinApplication('/usr/bin/same', {'version': '1'}, True, i18n)
        deb = DebGetApplication('same', None, ('1', 'installed'), 'github', None, {})
        snap = SnapApplication(id='same', name='same', installed=True, version='1')
        snap_instance = SnapApplication(id='same', name='same_other', installed=True, version='1')
        flatpak = FlatpakApplication(id='same', name='same', branch='stable', arch='x86_64', origin='flathub')
        image = AppImage(name='same', installed=True, install_id='same', install_dir='/old/same')
        catalogue_image = AppImage(name='same', catalogue_id='same')

        models = [bin_user, bin_system, deb, snap, snap_instance, flatpak, image, catalogue_image]
        self.assertEqual(len(models), len({package_view_key(model) for model in models}))
        for field, value in (('branch', 'beta'), ('arch', 'aarch64'), ('origin', 'other'),
                             ('runtime', True), ('partial', True), ('update_component', True)):
            with self.subTest(field=field):
                variant = copy(flatpak)
                setattr(variant, field, value)
                self.assertNotEqual(package_view_key(flatpak), package_view_key(variant))

        moved_image = AppImage(name='renamed', installed=True, install_id='same', install_dir='/new/same')
        self.assertEqual(package_view_key(image), package_view_key(moved_image))
        storeless_snap = SnapApplication(name='same', installed=True, version='2')
        self.assertEqual(package_view_key(snap), package_view_key(storeless_snap))
        self.assertIsNone(package_view_key(AppImage(name='same', installed=True)))

    def test_update_marks_survive_pages_filters_and_refreshed_flatpak_scopes(self):
        window = self.window
        window.display_limit = 1

        def flatpak(scope, version):
            return FlatpakApplication(id='org.example.Same', name='Same', installed=True, update=True,
                                      installation=scope, branch='stable', arch='x86_64', origin='flathub',
                                      version=version)

        system, user = flatpak('system', '1'), flatpak('user', '1')
        self.refresh_installed([system, user])
        self.update_toggle().click()
        self.assertFalse(window.pkgs[0].update_checked)
        window.next_page.click()
        self.assertIs(window.pkgs[0].model, user)
        self.assertTrue(window.pkgs[0].update_checked)

        self.filter_name('missing')
        self.assertEqual('0', window.label_displayed.text())
        self.filter_name('')
        self.assertIs(window.pkgs[0].model, system)
        self.assertFalse(window.pkgs[0].update_checked)

        updated_user, updated_system = flatpak('user', '2'), flatpak('system', '2.1')
        self.refresh_installed([updated_user, updated_system], pkg_types={FlatpakApplication})
        self.assertIs(window.pkgs[0].model, updated_user)
        self.assertTrue(window.pkgs[0].update_checked)
        window.next_page.click()
        self.assertIs(window.pkgs[0].model, updated_system)
        self.assertFalse(window.pkgs[0].update_checked)
        self.assertTrue(self.update_toggle().isChecked())
        self.update_toggle().click()
        self.assertTrue(window.pkgs[0].update_checked)

    def test_update_marks_survive_an_unavailable_update_and_expire_on_removal(self):
        def image(install_id, update=True):
            package = AppImage(name='Same', installed=True, install_id=install_id)
            package.update = update
            return package

        window = self.window
        original, other = image('original'), image('other')
        self.refresh_installed([original, other])
        self.update_toggle().click()

        self.refresh_installed([image('original', update=False), other], pkg_types={AppImage})
        self.assertEqual([other], [view.model for view in window.pkgs])
        self.refresh_installed([image('original'), other])
        self.assertEqual([False, True], [view.update_checked for view in window.pkgs])

        self.refresh_installed([other], pkg_types={AppImage})
        self.refresh_installed([image('original'), other])
        self.assertEqual([True, True], [view.update_checked for view in window.pkgs])

    def test_keyboard_moves_and_marks_the_correct_scope_and_opens_its_upgrade_action(self):
        window = self.window
        table = window.table_apps
        scopes = [FlatpakApplication(id='org.example.Same', name='Same', installed=True, update=True,
                                     version='1', latest_version='2', installation=scope)
                  for scope in ('system', 'user')]
        self.refresh_installed(scopes)
        table.setFocus()
        table.selectRow(0)
        QTest.keyClick(table, Qt.Key_Down)
        active = table.currentIndex().data(PackageTableModel.PackageRole)
        self.assertIs(active.model, scopes[1])

        QTest.keyClick(table, Qt.Key_Space)
        self.assertTrue(window.pkgs[0].update_checked)
        self.assertFalse(active.update_checked)
        self.assertTrue(self.update_toggle(1).isChecked())
        self.assertEqual(1, table.currentIndex().row())

        opened = []

        def choose_upgrade():
            menu = self.qt.activePopupWidget()
            opened.append(isinstance(menu, QMenu))
            if isinstance(menu, QMenu):
                QTest.keyClick(menu, Qt.Key_Down)
                QTest.keyClick(menu, Qt.Key_Return)
                if menu.isVisible():
                    menu.close()

        with patch.object(window, 'upgrade_package') as upgrade:
            QTimer.singleShot(0, choose_upgrade)
            QTest.keyClick(table, Qt.Key_F10, Qt.ShiftModifier)
            self.assertEqual([True], opened)
            upgrade.assert_called_once_with(active)

    def test_tab_reaches_the_run_control_and_keeps_focus_when_the_row_updates(self):
        window = self.window
        table = window.table_apps
        app = FlatpakApplication(id='org.example.App', name='App', installed=True)
        self.refresh_installed([app])
        table.setFocus()
        table.selectRow(0)
        index = table.model().index(0, PackageColumn.LAUNCH)
        run = table.indexWidget(index).findChild(QToolButton, 'app_run')
        self.assertTrue(run.accessibleName())
        self.assertFalse(run.icon().pixmap(run.iconSize()).isNull())
        for _ in range(25):
            focused = self.qt.focusWidget()
            if focused is run or focused is None:
                break
            QTest.keyClick(focused, Qt.Key_Tab)
        self.assertIs(run, self.qt.focusWidget())
        pkg = index.data(PackageTableModel.PackageRole)
        table.update_package(pkg)
        run = table.indexWidget(index).findChild(QToolButton, 'app_run')
        self.assertIs(run, self.qt.focusWidget())
        with patch.object(window, 'begin_launch_package') as launch:
            QTest.keyClick(run, Qt.Key_Space)
            launch.assert_called_once_with(pkg)

    def test_tab_scrolls_to_row_buttons_without_changing_the_active_package(self):
        window = self.window
        table = window.table_apps
        panel = self.full_view()
        window.display_limit = 30
        self.refresh_installed([FlatpakApplication(id=f'org.example.App{i}', name=f'App{i}', installed=True,
                                                   version='1', latest_version='2', update=True)
                                for i in range(24)])
        self.qt.setActiveWindow(window)
        table.selectRow(0)
        self.update_toggle(1).click()
        marks = [pkg.update_checked for pkg in window.pkgs]
        self.assertEqual({False, True}, set(marks))
        active = table.active_package()
        runs = [table.indexWidget(table.model().index(row, PackageColumn.LAUNCH)).findChild(QToolButton, 'app_run')
                for row in range(24)]
        viewport = table.viewport()
        bar = table.verticalScrollBar()

        def walk(buttons, modifiers):
            seen = []
            for _ in range(300):
                QTest.keyClick(self.qt.focusWidget(), Qt.Key_Tab, modifiers)
                focused = self.qt.focusWidget()
                if table.isAncestorOf(focused) and isinstance(focused, QToolButton):
                    rect = QRect(focused.mapTo(viewport, QPoint()), focused.size())
                    self.assertTrue(viewport.rect().contains(rect), (focused.objectName(), rect, viewport.rect()))
                if focused in runs:
                    self.qt.processEvents()
                    self.assertIs(focused, self.qt.focusWidget())
                    self.assertFalse(focused.visibleRegion().isEmpty())
                    seen.append(focused)
                    if len(seen) == len(buttons):
                        break
            self.assertEqual(buttons, seen)
            self.assertIs(active, table.active_package())
            self.assertEqual(marks, [pkg.update_checked for pkg in window.pkgs])

        for mode in ('full', 'normal', 'compact'):
            with self.subTest(mode=mode), patch.object(window, 'begin_launch_package') as launch:
                window.view_actions[mode].trigger()
                self.qt.processEvents()
                self.wait_for_fitted_columns()
                self.assertGreater(bar.maximum(), 0)
                table.setFocus()
                table.scrollToBottom()
                if mode == 'full':
                    clear = panel.findChild(QPushButton, 'batch_clear')
                    clear.setFocus()
                    self.assertIs(clear, self.qt.focusWidget())
                walk(runs, Qt.NoModifier)
                self.assertEqual(bar.maximum(), bar.value())
                launch.assert_not_called()
                QTest.keyClick(runs[-1], Qt.Key_Space)
                launch.assert_called_once_with(window.pkgs[-1])
                walk(runs[-2::-1], Qt.ShiftModifier)
                self.assertEqual(0, bar.value())
                launch.assert_called_once_with(window.pkgs[-1])

    def test_rebuilt_launch_button_scrolls_only_on_keyboard_traversal(self):
        table = self.window.table_apps
        self.full_view()
        self.window.display_limit = 30
        self.refresh_installed([FlatpakApplication(id=f'org.example.App{i}', name=f'App{i}', installed=True)
                                for i in range(24)])
        self.qt.setActiveWindow(self.window)
        table.selectRow(0)
        table.update_package(self.window.pkgs[-1])
        self.qt.processEvents()
        index = table.model().index(23, PackageColumn.LAUNCH)
        run = table.indexWidget(index).findChild(QToolButton, 'app_run')
        bar = table.verticalScrollBar()
        self.assertGreater(bar.maximum(), 0)
        table.scrollToTop()
        run.setFocus(Qt.OtherFocusReason)
        self.assertIs(run, self.qt.focusWidget())
        self.assertEqual(0, bar.value())
        table.setFocus()
        run.setFocus(Qt.BacktabFocusReason)
        self.assertEqual(bar.maximum(), bar.value())
        self.assertEqual(0, table.currentIndex().row())

    def test_application_icons_and_actions_are_separate_for_all_backends(self):
        table = self.window.table_apps
        image = AppImage(name='Image', installed=True, version='1', i18n=self.window.i18n)
        image.icon_path = image.get_type_icon_path()
        models = [image,
                  FlatpakApplication(id='org.example.App', name='App', installed=True, version='2'),
                  SnapApplication(id='sample', name='Snap', installed=True, version='3'),
                  BinApplication('/usr/bin/sample', {'version': '4'}, False, self.window.i18n),
                  DebGetApplication('deb', None, ('5', 'installed'), 'github', None, {})]
        views = [PackageView(model, self.window.i18n) for model in models]
        table.update_packages(views)
        header = table.horizontalHeader()
        self.assertEqual(header.visualIndex(PackageColumn.NAME) - 1, header.visualIndex(PackageColumn.INSTALLED))
        for width in (960, 1250):
            self.window.resize(width, 600)
            self.qt.processEvents()
            self.assertEqual(table.ICON_COLUMN_WIDTH, table.columnWidth(PackageColumn.ICON))
            self.assertEqual(table.LAUNCH_COLUMN_WIDTH, table.columnWidth(PackageColumn.LAUNCH))
        placeholders, type_images = [], []
        for row, model in enumerate(models):
            with self.subTest(backend=model.get_type()):
                def cell(column):
                    return table.indexWidget(table.model().index(row, column))

                placeholders.append(cell(PackageColumn.ICON).pixmap().toImage())
                type_label = cell(PackageColumn.TYPE)
                type_images.append(type_label.pixmap().toImage())
                self.assertIn(views[row].get_type_label(), type_label.toolTip())
                self.assertEqual(views[row].get_type_label(), type_label.accessibleName())
                version = cell(PackageColumn.VERSION).findChild(QLabel, 'app_version')
                self.assertEqual(model.version, version.text())
                self.assertIsNone(cell(PackageColumn.ACTIONS).findChild(QToolButton, 'app_run'))
                self.assertIsNotNone(cell(PackageColumn.ACTIONS).findChild(QToolButton, 'app_info'))
                self.assertIsNotNone(cell(PackageColumn.INSTALLATION).findChild(QToolButton, 'bt_uninstall'))
                if model.can_be_run():
                    run = cell(PackageColumn.LAUNCH).findChild(QToolButton, 'app_run')
                    with patch.object(self.window, 'begin_launch_package') as launch:
                        QTest.mouseClick(run, Qt.LeftButton)
                    launch.assert_called_once_with(views[row])
                else:
                    self.assertIsNone(cell(PackageColumn.LAUNCH))
        self.assertTrue(all(not icon.isNull() and icon == placeholders[0] for icon in placeholders))
        self.assertTrue(all(icon != placeholders[0] for icon in type_images))

    def test_compact_row_controls_are_centred_and_publisher_owns_verification(self):
        w = self.window
        w.resize(1200, 620)
        table = w.table_apps
        app = SnapApplication(id='demo', name='Demo', installed=True, version='1', app=True,
                              publisher='Vendor', verified_publisher=True)
        app.update = True
        self.refresh_installed([app])
        self.wait_for_fitted_columns()
        publisher = table.indexWidget(table.model().index(0, PackageColumn.PUBLISHER))
        badge = publisher.findChild(QLabel, 'icon_publisher_verified')
        name = publisher.findChild(QLabel, 'app_publisher')
        for width in (92, 250):
            publisher.resize(width, publisher.height())
            publisher.layout().activate()
            self.assertLess(name.geometry().right(), badge.x())
            self.assertLessEqual(badge.x() - name.geometry().right(), 6)
            self.assertLessEqual(name.width(), name.sizeHint().width())
        uninstall = table.findChild(QToolButton, 'bt_uninstall')
        self.assertFalse(uninstall.text())
        self.assertTrue(uninstall.accessibleName() and uninstall.toolTip())
        self.assertFalse(uninstall.icon().isNull())
        for height in (38, 51):
            table.setRowHeight(0, height)
            self.qt.processEvents()
            for column in (PackageColumn.INSTALLATION, PackageColumn.ACTIONS, PackageColumn.UPDATES):
                editor = table.indexWidget(table.model().index(0, column))
                for button in editor.findChildren(QToolButton):
                    self.assertLessEqual(abs(2 * button.y() + button.height() - editor.height()), 1)
                    self.assertLess(button.height(), editor.height())

    def test_available_application_icons_keep_a_small_footprint_with_a_fallback(self):
        table = self.window.table_apps
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'icon.png'
            pixmap = QPixmap(96, 48)
            pixmap.fill(Qt.red)
            self.assertTrue(pixmap.save(str(path)))
            url = 'https://example.invalid/icon.png'
            image = AppImage(name='Image', icon_path=str(path), installed=True, i18n=self.window.i18n)
            flatpak = FlatpakApplication(id='org.example.App', name='App', installed=True)
            flatpak.icon_url = url
            table.icon_cache.add(url, {'icon': QIcon(pixmap), 'bytes': None})
            views = [PackageView(model, self.window.i18n) for model in (image, flatpak)]
            table.update_packages(views)
            self.assertTrue(table.icons._files.waitForDone(2000))
            self.qt.processEvents()

            def rendered_icon(row):
                index = table.model().index(row, PackageColumn.ICON)
                return table.indexWidget(index).pixmap().toImage()

            for row in (0, 1):
                icon = rendered_icon(row)
                self.assertLessEqual(icon.width() / icon.devicePixelRatio(), table.DEFAULT_ICON_SIZE.width())
                self.assertEqual(Qt.red, icon.pixelColor(icon.width() // 2, icon.height() // 2))
            path.write_bytes(b'broken image')
            table.update_package(views[0])
            self.assertTrue(table.icons._files.waitForDone(2000))
            self.qt.processEvents()
            self.assertNotEqual(rendered_icon(0), rendered_icon(1))
            self.assertFalse(rendered_icon(0).isNull())

    def test_description_text_aligns_with_and_without_dependency_buttons(self):
        window, table = self.window, self.window.table_apps
        links = (DependencyLink('Editor', 'app/org.example.Editor/x86_64/stable', 'user', ('runtime',)),)
        summary = 'Hello ' * 60
        apps = [FlatpakApplication(id=f'org.example.App{i}', name=f'App{i}', installed=True,
                                   description='  ' + summary + '\nFull details & notes',
                                   dependencies=links if i else None, dependents=links if i == 2 else None)
                for i in range(3)]
        window.resize(1500, 620)
        self.refresh_installed(apps)
        table.clearFocus()
        for width in (1500, 1160, 820):
            window.resize(width, 620)
            self.wait_for_table_layout()
            self.wait_for_fitted_columns()
            starts = []
            for row in range(3):
                index = table.model().index(row, PackageColumn.DESCRIPTION)
                self.assertEqual(summary.strip(), index.data())
                self.assertIn('Full details &amp; notes', index.data(Qt.ToolTipRole))
                rect = table.visualRect(index)
                self.assertEqual(table.rowHeight(0), rect.height())
                editor = table.indexWidget(index)
                if editor:
                    label = editor.findChild(ElidedLabel, 'app_description')
                    self.assertEqual(index.data(Qt.ToolTipRole), label.toolTip())
                    buttons = editor.findChildren(QToolButton)
                    self.assertEqual(row, len(buttons))
                    for button in buttons:
                        self.assertTrue(button.accessibleName())
                        self.assertTrue(editor.rect().contains(button.geometry()))
                    if width > 820:
                        self.assertTrue(label.displayed_text().endswith('…'))
                if width > 820:
                    # Measure the first visible stroke, including both the delegate and label margins.
                    image = table.viewport().grab(rect).toImage()
                    band = range(image.height() // 4, image.height() * 3 // 4)
                    starts.append(next(x for x in range(image.width())
                                       if any(abs(image.pixelColor(x, y).lightness() -
                                                  image.pixelColor(0, y).lightness()) > 36 for y in band)))
            if starts:
                self.assertLessEqual(max(starts) - min(starts), 1, starts)

    def test_runtime_controls_keep_their_tooltips_and_dispatch(self):
        window = self.window
        window.resize(1150, 620)
        table = window.table_apps
        runtime = FlatpakApplication(id='org.example.Platform', name='Platform', installed=True, runtime=True,
                                     branch='24.08', installation='user', description='Long runtime description ' * 20,
                                     ref='runtime/org.example.Platform/x86_64/24.08', pin_rules=[],
                                     runtime_apps=[('App', 'app/org.example.App/x86_64/stable', 'user')])
        self.refresh_installed([runtime])

        version = table.indexWidget(table.model().index(0, PackageColumn.VERSION))
        details = table.indexWidget(table.model().index(0, PackageColumn.DESCRIPTION))
        self.assertIsNone(table.indexWidget(table.model().index(0, PackageColumn.LAUNCH)))
        pin = version.findChild(QToolButton, 'flatpak_pin')
        usage = details.findChild(QToolButton, 'flatpak_runtime_apps')
        self.assertIn('24.08', version.findChild(QLabel, 'app_version').text())
        description = details.findChild(QLabel, 'app_description')
        self.assertEqual(runtime.description.strip(), description.text())
        self.assertIn('…', description.displayed_text())
        self.assertIn(runtime.description, description.toolTip())
        self.assertIn(runtime.ref, usage.toolTip())
        self.assertEqual(': 1', usage.text())
        self.assertFalse(usage.icon().isNull())
        self.assertEqual(window.i18n['flatpak.runtime.apps'].format(1), usage.accessibleName())
        self.assertIn(usage.accessibleName(), usage.toolTip())
        with patch.object(window, 'begin_execute_custom_action') as execute:
            QTest.mouseClick(pin, Qt.LeftButton)
            row, action = execute.call_args.args
            self.assertIs(row.model, runtime)
            self.assertEqual('pin_runtime', action.manager_method)

        for mode in ('normal', 'compact'):
            window._change_view(mode)
            QTest.mouseClick(usage, Qt.LeftButton)
            popup = QApplication.activePopupWidget()
            self.assertIsInstance(popup, RuntimeUsage)
            self.assertIn(runtime.ref, popup.details.toPlainText())
            self.assertIn('app/org.example.App/x86_64/stable', popup.details.toPlainText())
            self.assertTrue(popup.screen().availableGeometry().contains(popup.geometry()))
            QTest.keyClick(popup.details, Qt.Key_Escape)
            self.assertFalse(popup.isVisible())

    def test_runtime_usage_in_inspector_scrolls_copies_and_returns_to_the_card(self):
        panel = self.full_view()
        runtime = FlatpakApplication(id='org.example.Platform', name='Platform', installed=True, runtime=True,
                                     branch='24.08', installation='user', ref='runtime/org.example.Platform/x86_64/24.08',
                                     extension_parents=['org.example.Parent'],
                                     runtime_apps=[('App', f'app/org.example.App{i}/x86_64/stable', 'user')
                                                   for i in range(50)])
        self.refresh_installed([runtime])
        self.window.table_apps.selectRow(0)
        button = panel.findChild(QPushButton, 'inspector_runtime_apps')
        button.click()
        usage = panel.findChild(RuntimeUsage)
        self.assertTrue(usage.isVisible())
        text = usage.details.toPlainText()
        for value in (runtime.ref, 'org.example.Parent', 'App49', '50'):
            self.assertIn(value, text)
        self.assertEqual(0, usage.details.horizontalScrollBar().maximum())
        self.assertGreater(usage.details.verticalScrollBar().maximum(), 0)
        usage.findChild(QPushButton, 'runtime_usage_copy').click()
        self.assertEqual(text, QApplication.clipboard().text())
        back = usage.findChild(QPushButton, 'runtime_usage_back')
        self.assertEqual(self.window.i18n['back'].capitalize(), back.text())
        back.click()
        self.assertIs(panel.active.model, runtime)
        self.assertTrue(panel.widget().findChild(QPushButton, 'inspector_runtime_apps').isVisible())

    def test_intermediate_component_shows_two_distinct_dependency_directions(self):
        table = self.window.table_apps
        runtime = FlatpakApplication(id='org.example.Platform', name='Platform', installed=True, runtime=True,
                                     branch='stable', installation='user', ref='runtime/org.example.Platform/x86_64/stable',
                                     dependencies=(DependencyLink('Locale', 'runtime/org.example.Platform.Locale/x86_64/stable',
                                                                   'user', ('extension',)),),
                                     dependents=(DependencyLink('Editor', 'app/org.example.Editor/x86_64/stable',
                                                                'user', ('runtime',)),))
        self.refresh_installed([runtime])
        details = table.indexWidget(table.model().index(0, PackageColumn.DESCRIPTION))
        uses = details.findChild(QToolButton, 'package_dependencies')
        used_by = details.findChild(QToolButton, 'flatpak_runtime_apps')
        self.assertEqual(uses.size(), used_by.size())
        self.assertNotEqual(uses.icon().cacheKey(), used_by.icon().cacheKey())
        for button, expected, other in ((uses, 'Locale', 'Editor'), (used_by, 'Editor', 'Locale')):
            button.click()
            popup = QApplication.activePopupWidget()
            self.assertIsInstance(popup, RuntimeUsage)
            self.assertIn(expected, popup.details.toPlainText())
            self.assertNotIn(other, popup.details.toPlainText())
            popup.close()

    def test_dependency_buttons_switch_inspector_direction_without_changing_row(self):
        table = self.window.table_apps
        panel = self.full_view()
        description = 'A dependency may be shared by multiple installed applications. ' * 60
        flatpak = FlatpakApplication(id='org.example.Platform', name='Platform', installed=True, runtime=True,
                                     description=description, installation='user',
                                     ref='runtime/org.example.Platform/x86_64/stable',
                                     dependencies=(DependencyLink('Locale', 'runtime/org.example.Locale/x86_64/stable',
                                                                   'user', ('extension',)),),
                                     dependents=(DependencyLink('Editor', 'app/org.example.Editor/x86_64/stable',
                                                                'user', ('runtime',)),))
        snap = SnapApplication(id='provider', name='provider', installed=True, app_type='base',
                               description=description)
        snap.dependencies = (DependencyLink('core22', 'core22', 'system', ('base',)),)
        snap.dependents = (DependencyLink('viewer', 'viewer', 'system', ('content',)),)

        for package in (flatpak, snap):
            with self.subTest(backend=package.get_type()):
                self.refresh_installed([package])
                table.selectRow(0)
                row = table.active_package()
                self.assertIs(package, row.model)
                details = panel.widget().findChild(QScrollArea, 'inspector_details')
                self.qt.processEvents()
                scroll = details.verticalScrollBar()
                offset = scroll.maximum() // 2
                self.assertGreater(offset, 0)
                scroll.setValue(offset)

                cell = table.indexWidget(table.model().index(0, PackageColumn.DESCRIPTION))
                uses = cell.findChild(QToolButton, 'package_dependencies')
                used_by = cell.findChild(QToolButton, 'flatpak_runtime_apps')
                dependency, dependent = package.dependencies[0].identifier, package.dependents[0].identifier
                for button, direction, expected, other in (
                    (uses, 'uses', dependency, dependent),
                    (used_by, 'used_by', dependent, dependency),
                    (uses, 'uses', dependency, dependent),
                ):
                    QTest.mouseClick(button, Qt.LeftButton)
                    usage = panel.widget().findChild(RuntimeUsage)
                    self.assertIsNotNone(usage)
                    self.assertEqual(self.window.i18n['dependency.' + direction], usage.accessibleName())
                    self.assertIn(expected, usage.details.toPlainText())
                    self.assertNotIn(other, usage.details.toPlainText())
                    self.assertIs(row, table.active_package())
                    self.assertIs(row, panel.active)

                QTest.mouseClick(uses, Qt.LeftButton)
                self.assertIs(usage, panel.widget().findChild(RuntimeUsage))
                QTest.mouseClick(usage.findChild(QPushButton, 'runtime_usage_back'), Qt.LeftButton)
                details = panel.widget().findChild(QScrollArea, 'inspector_details')
                self.assertEqual(offset, details.verticalScrollBar().value())

    def test_late_metadata_and_icons_cannot_land_on_another_page_or_scope(self):
        window = self.window
        table = window.table_apps
        window.display_limit = 1
        url = 'https://example.invalid/icon.svg'
        scopes = [FlatpakApplication(id='org.example.Same', name='Same', installed=True, installation=scope)
                  for scope in ('system', 'user')]
        for package in scopes:
            package.icon_url = url
        self.refresh_installed(scopes)
        first = window.pkgs[0]
        svg = b'<svg xmlns="http://www.w3.org/2000/svg" width="12" height="12"><circle r="6"/></svg>'
        window.context.internet_checker.offline = False
        with (patch('dylathleen.view.qt.application_icons.download', return_value=svg),
              patch.object(window.manager, 'cache_to_disk') as cache):
            # Leave the first reply queued on the GUI thread while changing scope.
            table.set_download_icons(True)
            self.assertTrue(table.icons._files.waitForDone(2000))
            self.qt.processEvents()
            self.assertTrue(table.icons._network.waitForDone(2000))
            window.next_page.click()
            second = window.pkgs[0]
            self.assertIs(second.model, scopes[1])
            inspector = self.full_view()
            table.setCurrentIndex(table.model().index(0, PackageColumn.NAME))
            self.assertIs(inspector.active, second)
            self.assertIs(table.active_package(), second)
            card = inspector.widget()
            with (patch.object(table, 'update_package', wraps=table.update_package) as update,
                  patch.object(table, '_update_icon', wraps=table._update_icon) as paint):
                window._update_package_data(first)
                update.assert_not_called()
                paint.assert_not_called()
                cache.assert_not_called()
                self.assertIs(card, inspector.widget())

                ready = QSignalSpy(table.icons.changed)
                self.assertTrue(ready.wait(2000))
                self.assertEqual(1, len(ready))
                self.assertIs(second, ready[0][0])
                label = table.indexWidget(table.model().index(0, PackageColumn.ICON))
                self.assertIs(label, paint.call_args.args[0])
                self.assertIsNot(card, inspector.widget())
                self.assertIs(second, inspector.active)
                self.assertTrue(table.icons._files.waitForDone(2000))
                cache.assert_called_once()
                self.assertEqual('user', cache.call_args.kwargs['pkg'].installation)

    def test_active_row_returns_after_paging_and_filtering_independently_of_marks(self):
        window = self.window
        table = window.table_apps
        window.display_limit = 1
        alpha = FlatpakApplication(id='org.example.Alpha', name='Alpha', installed=True, update=True)
        beta = FlatpakApplication(id='org.example.Beta', name='Beta', installed=True, update=True)
        self.refresh_installed([alpha, beta])

        name_cell = table.visualRect(table.model().index(0, PackageColumn.NAME))
        QTest.mouseClick(table.viewport(), Qt.LeftButton, pos=name_cell.center())
        self.assertEqual(0, table.currentIndex().row())
        self.update_toggle().click()
        self.assertFalse(window.pkgs[0].update_checked)
        self.assertEqual(0, table.currentIndex().row())

        window.next_page.click()
        self.assertEqual(-1, table.currentIndex().row())
        self.assertTrue(window.pkgs[0].update_checked)
        window.previous_page.click()
        self.assertEqual(0, table.currentIndex().row())
        self.assertEqual(PackageColumn.NAME, table.currentIndex().column())

        self.filter_name('beta')
        self.assertEqual(-1, table.currentIndex().row())
        self.filter_name('missing')
        self.assertEqual(-1, table.currentIndex().row())
        self.filter_name('')
        self.assertEqual(0, table.currentIndex().row())
        self.assertIs(window.pkgs[table.currentIndex().row()].model, alpha)
        self.assertTrue(table.selectionModel().isSelected(table.currentIndex()))
        self.assertFalse(window.pkgs[0].update_checked)

        self.search_catalogue('beta', installed=[beta])
        self.assertEqual(-1, table.currentIndex().row())
        window.findChild(QPushButton, 'bt_installed').click()
        self.wait_for_action()
        self.assertEqual(0, table.currentIndex().row())
        self.assertIs(window.pkgs[0].model, alpha)
        self.assertFalse(window.pkgs[0].update_checked)

        table.clearSelection()
        self.filter_name('')
        self.assertEqual(-1, table.currentIndex().row())

    def test_active_row_tracks_flatpak_scope_across_snapshots(self):
        def flatpak(scope, version):
            return FlatpakApplication(id='org.example.Same', name='Same', installed=True,
                                      installation=scope, branch='stable', arch='x86_64', version=version)

        window = self.window
        table = window.table_apps
        system, user = flatpak('system', '1'), flatpak('user', '1')
        self.refresh_installed([system, user])
        table.selectRow(0)

        refreshed_user, refreshed_system = flatpak('user', '2'), flatpak('system', '2.1')
        self.refresh_installed([refreshed_user, refreshed_system], pkg_types={FlatpakApplication})
        self.assertEqual(1, table.currentIndex().row())
        self.assertIs(window.pkgs[1].model, refreshed_system)

        final_system, final_user = flatpak('system', '3'), flatpak('user', '3')
        self.refresh_installed([final_system, final_user])
        self.assertEqual(0, table.currentIndex().row())
        self.assertIs(window.pkgs[0].model, final_system)

        self.refresh_installed([final_user], pkg_types={FlatpakApplication})
        self.assertEqual(-1, table.currentIndex().row())
        self.refresh_installed([final_system, final_user])
        self.assertEqual(-1, table.currentIndex().row())

    def test_failed_inventory_read_keeps_active_row_and_manual_update_mark(self):
        window = self.window
        app = FlatpakApplication(id='org.example.App', name='App', installed=True, update=True)
        self.refresh_installed([app])
        window.table_apps.selectRow(0)
        self.update_toggle().click()

        with patch.object(window.manager, 'read_installed', side_effect=OSError('inventory unavailable')), \
                patch.object(window.manager, 'get_managed_types', return_value={FlatpakApplication}), \
                patch('dylathleen.view.qt.thread.traceback.print_exc') as report_error:
            window.begin_refresh_packages(pkg_types={FlatpakApplication})
            self.wait_for_action()
            report_error.assert_called_once()

        self.assertEqual(0, window.table_apps.currentIndex().row())
        self.assertIs(window.pkgs[0].model, app)
        self.assertFalse(window.pkgs[0].update_checked)

    def test_partial_upgrade_refresh_retains_failed_and_unattempted_inventories(self):
        window = self.window
        image = AppImage(name='Alpha', install_id='alpha', installed=True, version='1')
        refreshed = AppImage(name='Alpha', install_id='alpha', installed=True, version='2')
        flatpak = FlatpakApplication(id='org.example.Beta', name='Beta', installed=True, update=True)
        snap = SnapApplication(name='zulu', installed=True)
        self.refresh_installed([image, flatpak, snap])
        table = window.table_apps
        name_cell = table.visualRect(table.model().index(0, PackageColumn.NAME))
        QTest.mouseClick(table.viewport(), Qt.LeftButton, pos=name_cell.center())
        self.assertIs(flatpak, table.currentIndex().data(PackageTableModel.PackageRole).model)
        self.update_toggle().click()

        manager = window.manager
        image_backend = Mock()
        image_backend.get_managed_types.return_value = {AppImage}
        image_backend.read_installed_after_transaction.return_value = SearchResult([refreshed], None, 1)
        flatpak_backend = Mock()
        flatpak_backend.get_managed_types.return_value = {FlatpakApplication}
        flatpak_backend.read_installed_after_transaction.side_effect = OSError('inventory unavailable')
        snap_backend = Mock()
        snap_backend.get_managed_types.return_value = {SnapApplication}
        pkg_types = {AppImage, FlatpakApplication}

        with (patch.object(manager, 'managers', [image_backend, flatpak_backend, snap_backend]),
              patch.dict(manager.map, {AppImage: image_backend, FlatpakApplication: flatpak_backend,
                                       SnapApplication: snap_backend}),
              patch.object(manager, '_can_work', return_value=True),
              patch.object(manager.context, 'is_internet_available', return_value=False),
              patch.object(manager.logger, 'exception') as report_error,
              patch.object(window, 'update_custom_actions'),
              patch('dylathleen.view.qt.window.notify_tray')):
            window._finish_upgrade_selected({'success': False, 'types': pkg_types, 'cancelled': True,
                                             'queue': QueueProgress(3, succeeded=1, cancelled=1)})
            self.wait_for_action()

        image_backend.read_installed_after_transaction.assert_called_once()
        flatpak_backend.read_installed_after_transaction.assert_called_once()
        snap_backend.read_installed_after_transaction.assert_not_called()
        report_error.assert_called_once()
        self.assertIs(refreshed, window.pkgs_installed[0].model)
        self.assertIs(flatpak, window.pkgs_installed[1].model)
        self.assertIs(snap, window.pkgs_installed[2].model)
        self.assertIs(flatpak, window.pkgs[window.table_apps.currentIndex().row()].model)
        self.assertEqual(0, window.table_apps.currentIndex().row())
        self.assertFalse(window.pkgs[0].update_checked)

    def test_install_moves_a_catalogue_row_to_its_confirmed_identity(self):
        window = self.window
        existing = AppImage(name='Zulu', installed=True, install_id='zulu')
        source = AppImage(name='Alpha', catalogue_id='alpha')
        self.refresh_installed([existing])
        self.search_catalogue('appimage', new=[source])
        window.table_apps.selectRow(0)

        def install(pkg, *_):
            pkg.install_id = 'installed-alpha'
            pkg.installed = True
            return TransactionResult(True, [pkg], [])

        with (patch.object(window.manager, 'install', side_effect=install),
              patch.object(window.manager, 'requires_root', return_value=False)):
            window.install(window.pkgs[0])
            self.wait_for_action()

        self.assertIsNone(source.install_id)
        self.assertEqual('installed-alpha', window.pkgs[0].model.install_id)
        self.assertEqual(0, window.table_apps.currentIndex().row())
        self.assertEqual(['Alpha', 'Zulu'], [row.name for row in window.pkgs_installed])

    def test_cancelled_install_does_not_apply_staged_model_fields(self):
        window = self.window
        source = AppImage(name='Alpha', catalogue_id='alpha')
        self.search_catalogue('appimage', new=[source])
        window.table_apps.selectRow(0)

        def cancel(pkg, *_):
            pkg.install_id = 'temporary'
            raise UpgradeCancelled()

        with (patch.object(window.manager, 'install', side_effect=cancel),
              patch.object(window.manager, 'requires_root', return_value=False),
              patch('dylathleen.view.qt.window.util.notify_user') as notify):
            window.install(window.pkgs[0])
            self.wait_for_action()
            notify.assert_not_called()

        self.assertEqual([], window.pkgs_installed)
        self.assertIsNone(source.install_id)
        self.assertEqual(package_view_key(source), window.pkgs[0].key)
        self.assertEqual(0, window.table_apps.currentIndex().row())

    def test_partial_install_applies_only_confirmed_changes_across_backends(self):
        window = self.window
        source = AppImage(name='Requested', catalogue_id='requested')
        dependency = AppImage(name='Additional', catalogue_id='additional')
        scopes = [FlatpakApplication(id='org.example.Tool', name='Tool', installed=True, update=True,
                                     installation=scope) for scope in ('user', 'system')]
        self.refresh_installed(scopes)
        for row in window.pkgs_installed:
            row.update_checked = False
        self.search_catalogue('tool', installed=scopes, new=[source, dependency])

        installed_dependency = AppImage(name='Additional', installed=True, install_id='additional-install')
        removed = copy(scopes[0])
        removed.installed = removed.update = False
        result = TransactionResult(False, [installed_dependency], [removed])
        with (patch.object(window.manager, 'install', return_value=result),
              patch.object(window.manager, 'requires_root', return_value=False),
              patch('dylathleen.view.qt.window.notify_tray') as notify):
            requested = next(row for row in window.pkgs if row.model is source)
            window.install(requested)
            self.wait_for_action()
            notify.assert_called_once()

        self.assertIs(requested.model, source)
        self.assertFalse(requested.model.installed)
        self.assertEqual([installed_dependency, scopes[1]], [row.model for row in window.pkgs_installed])
        self.assertIs(removed, next(row.model for row in window.pkgs_available if row.key == package_view_key(removed)))
        self.assertEqual({package_view_key(scopes[1])}, window._excluded_updates)

    def test_uninstall_matches_stable_identity_and_clamps_the_page(self):
        window = self.window
        window.display_limit = 1
        first = AppImage(name='Alpha', installed=True, install_id='first')
        last = AppImage(name='Zulu', installed=True, install_id='last', install_dir='/old/zulu')
        self.refresh_installed([first, last])
        window.next_page.click()
        window.table_apps.selectRow(0)

        removed = AppImage(name='Zulu', install_id='last', install_dir='/new/zulu')
        with (patch.object(window.manager, 'uninstall', return_value=TransactionResult(True, [], [removed])),
              patch.object(window.manager, 'requires_root', return_value=False),
              patch.object(window.manager, 'clean_cache_for'),
              patch('dylathleen.view.qt.window.notify_tray')):
            window.begin_uninstall(window.pkgs[0])
            self.wait_for_action()

        self.assertIs(window.pkgs[0].model, first)
        self.assertEqual('1–1 of 1', window.label_displayed.text())
        self.assertTrue(window.next_page.isHidden())
        self.assertEqual(-1, window.table_apps.currentIndex().row())

    def test_custom_queue_refreshes_after_a_partial_cancel_but_not_after_preflight_cancel(self):
        window = self.window
        initial = DebGetApplication('demo', None, ('1', 'installed'), 'github', None, {})
        current = DebGetApplication('demo', None, ('2', 'installed'), 'github', None, {})
        self.refresh_installed([initial])
        window.table_apps.selectRow(0)
        action = CustomSoftwareAction('cancel', 'cancel', None, 'fixture', requires_root=False,
                                      requires_confirmation=False, refresh=True)
        result = SearchResult(installed=[current], new=None, total=1)

        def cancel_after_change(*, watcher, **_):
            watcher.set_operation_queue([initial])
            watcher.finish_items([initial], Outcome.SUCCESS)
            raise UpgradeCancelled()

        with (patch.object(window.manager, 'read_installed', return_value=result) as read,
              patch.object(window.manager, 'execute_custom_action', side_effect=UpgradeCancelled()) as execute,
              patch('dylathleen.view.qt.window.notify_tray') as notify):
            window.begin_execute_custom_action(None, action)
            self.wait_for_action()
            read.assert_not_called()
            notify.assert_not_called()
            self.assertIs(initial, window.pkgs[0].model)

            execute.side_effect = cancel_after_change
            window.begin_execute_custom_action(None, action)
            self.wait_for_action()
            read.assert_called_once()
            self.assertTrue(read.call_args.kwargs['after_transaction'])
            notify.assert_called_once()

        self.assertIs(current, window.pkgs[0].model)
        self.assertEqual(0, window.table_apps.currentIndex().row())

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
        self.assertEqual(0, window.table_apps.model().rowCount())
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
        self.select_type('flatpak')

        self.refresh_installed([], pkg_types={FlatpakApplication})

        self.assertEqual([image], [row.model for row in window.matched_packages])
        types = window.type_navigator
        self.assertIn('flatpak', [types.item(row).data(Qt.UserRole) for row in range(types.count())])
        self.assertEqual('any', types.currentItem().data(Qt.UserRole))
        self.assertTrue(types.isVisible())
        self.refresh_installed([])
        self.assertEqual([], window.pkgs_installed)
        self.assertEqual(0, window.table_apps.model().rowCount())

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
        update_column = PackageColumn.UPDATES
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
        self.assertFalse(window.table_apps.isColumnHidden(PackageColumn.UPDATES))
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
            self.assertEqual(0, self.window.table_apps.model().rowCount())
            self.assertEqual('0', self.window.label_displayed.text())
            self.assertTrue(components.is_visible(SEARCH_BAR))
            self.assertTrue(components.is_visible(BT_REFRESH))

            with patch.object(manager, 'search', return_value=SearchResult.empty()) as search:
                self.window.search_bar.set_text('missing')
                self.window.search_bar.search_button.click()
                self.wait_for_action()
                search.assert_called_once_with(words='missing', disk_loader=None, limit=-1)

            self.assertEqual(0, self.window.table_apps.model().rowCount())
            self.assertTrue(components.is_visible(SEARCH_BAR))
            self.assertTrue(components.is_visible(BT_INSTALLED))
            self.assertIsNone(self.window.findChild(QWidget, 'suggestions'))
            self.assertIsNone(self.window.findChild(QWidget, 'combo_categories'))

            QTest.keyClick(self.window.installed_button, Qt.Key_Space)
            self.wait_for_action()
            self.assertTrue(components.is_visible(BT_REFRESH))
            self.assertTrue(self.window.installed_button.isChecked())
            read.assert_called_once()

    def test_search_status_and_formats_are_independent_of_matches(self):
        w = self.window
        nav = w.type_navigator
        for mode in ('normal', 'compact', 'full'):
            w._change_view(mode)
            for installed in (True, False, None):
                rows = [] if installed is None else [FlatpakApplication(id='a', name='A', installed=installed)]
                self.search_catalogue('example', installed=rows if installed else [], new=[] if installed else rows)
                self.assertTrue(nav.isVisible())
                self.assertEqual(['any', 'AppImage', 'flatpak', 'snap'],
                                 [nav.item(i).data(Qt.UserRole) for i in range(nav.count())])
                if rows:
                    index = w.table_apps.model().index(0, PackageColumn.INSTALLED)
                    self.assertIs(installed, index.data(Qt.UserRole))
                    self.assertEqual(w.i18n['installed' if installed else 'not_installed'].capitalize(),
                                     index.data(Qt.ToolTipRole))
                    self.select_type('snap')
                    self.assertFalse(w.pkgs)
                    self.select_type('any')
                    self.assertTrue(w.pkgs)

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

        types = window.type_navigator
        self.assertEqual(['All types', 'AppImage', 'bin', 'deb-get', 'Flatpak', 'Snap'],
                         [types.item(row).text() for row in range(types.count())])
        for pkg in packages:
            with self.subTest(manager=pkg.get_type()):
                item = self.select_type(pkg.get_type())
                self.assertEqual([pkg], [row.model for row in window.pkgs])
                self.assertEqual(item.text(), item.toolTip())
                self.assertEqual(item.text(), item.data(Qt.AccessibleTextRole))
                table = window.table_apps
                index = table.model().index(0, PackageColumn.TYPE)
                self.assertEqual(item.text(), index.data(Qt.AccessibleTextRole))
                self.assertEqual(item.icon().pixmap(window.windowHandle(), types.iconSize()).toImage(),
                                 table.indexWidget(index).pixmap().toImage())

        self.qt.setActiveWindow(window)
        types.setFocus()
        QTest.keyClick(types, Qt.Key_Home)
        self.wait_for_action()
        self.assertEqual('any', types.currentItem().data(Qt.UserRole))
        self.assertTrue(types.hasFocus())
        QTest.keyClick(types, Qt.Key_Down)
        self.wait_for_action()
        self.assertEqual('AppImage', types.currentItem().data(Qt.UserRole))
        self.select_type('flatpak')
        self.assertTrue(types.hasFocus())
        QTest.mouseClick(types.viewport(), Qt.LeftButton, Qt.ControlModifier,
                         types.visualItemRect(types.currentItem()).center())
        self.assertEqual([types.currentItem()], types.selectedItems())

        self.filter_name('missing')
        self.assertEqual([], window.pkgs)
        self.assertEqual('0', window.label_displayed.text())
        self.assertTrue(types.isVisible())
        self.assertEqual('flatpak', types.currentItem().data(Qt.UserRole))
        self.filter_name('')
        window.check_apps.setChecked(False)
        self.wait_for_action()
        self.assertEqual({packages[1].id, runtime.id}, {row.model.id for row in window.pkgs})

    def test_type_navigator_filters_catalogue_pages_and_returns_to_installed(self):
        window = self.window
        window.display_limit = 1
        installed_image = AppImage(name='Local image', installed=True, install_id='local')
        first = FlatpakApplication(id='org.example.Editor', name='Editor', installed=True)
        second = FlatpakApplication(id='org.example.Brush', name='Brush')
        snap = SnapApplication(id='paint', name='Paint', app=True)
        self.refresh_installed([installed_image, first])
        self.select_type(installed_image.get_type())

        self.search_catalogue('paint', installed=[first], new=[second, snap])
        types = window.type_navigator
        self.assertEqual(['any', 'AppImage', 'flatpak', 'snap'], [types.item(row).data(Qt.UserRole) for row in range(types.count())])
        self.assertEqual('any', types.currentItem().data(Qt.UserRole))
        self.select_type('flatpak')
        self.assertEqual([second], [row.model for row in window.pkgs])
        self.assertEqual('1–1 of 2', window.label_displayed.text())
        window.next_page.click()
        self.assertEqual([first], [row.model for row in window.pkgs])
        self.assertEqual('2–2 of 2', window.label_displayed.text())
        window.check_installed.click()
        self.wait_for_action()
        self.assertEqual([first], [row.model for row in window.pkgs])
        self.assertEqual('1–1 of 1', window.label_displayed.text())
        self.assertEqual('flatpak', types.currentItem().data(Qt.UserRole))

        window.installed_button.click()
        self.wait_for_action()
        self.assertEqual('any', types.currentItem().data(Qt.UserRole))
        self.assertEqual([first, installed_image], [row.model for row in window.matched_packages])
        self.assertEqual('1–1 of 2', window.label_displayed.text())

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
        owner = QWidget()
        owner.i18n = self.window.i18n
        table = PackagesTable(owner, None, False, logging.getLogger(__name__))
        table.setFixedSize(196, 74)
        for column in PackageColumn:
            table.setColumnHidden(column, column != PackageColumn.DESCRIPTION)
        table.setColumnWidth(PackageColumn.DESCRIPTION, 144)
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
                    table.update_packages([PackageView(app, owner.i18n)], update_check_enabled=False)
                    index = table.model().index(0, PackageColumn.DESCRIPTION)
                    self.qt.processEvents()
                    option = QStyleOptionViewItem()
                    table.itemDelegate().initStyleOption(option, index)
                    self.assertEqual(index.data(), i18n[key])
                    self.assertTrue(option.text.startswith(i18n[key].split()[0]))
                    self.assertTrue(index.data(Qt.ToolTipRole).startswith('<p>' + i18n[key] + '<br>'))
                    self.assertEqual(Qt.ElideRight, table.textElideMode())
                    self.assertFalse(table.horizontalScrollBar().isVisible())
