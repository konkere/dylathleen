from contextlib import ExitStack
from copy import copy
from types import SimpleNamespace
from unittest.mock import patch

from PyQt5.QtCore import QItemSelectionModel, QRect, QSize, Qt, QTimer
from PyQt5.QtGui import QContextMenuEvent, QFont
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QScrollArea, QLabel, QMenu, QPushButton, QToolButton, QWidget

from dylathleen.api.abstract.controller import InventoryState, SearchResult
from dylathleen.api.progress import package_key
from dylathleen.api.abstract.model import CustomSoftwareAction
from dylathleen.api.abstract.view import MessageType
from dylathleen.commons.app_launch import LaunchState
from dylathleen.commons.desktop_entry import LaunchCommand
from dylathleen.gems.appimage.model import AppImage
from dylathleen.gems.bin.model import BinApplication
from dylathleen.gems.debget.model import DebGetApplication
from dylathleen.gems.flatpak.model import FlatpakApplication
from dylathleen.gems.snap.model import SnapApplication
from dylathleen.view.qt.inspector import ICON_AREA, WrappedLabel
from dylathleen.view.qt.package_actions import inspector_actions, select_upgrade_targets, upgrade_build
from dylathleen.view.qt.workspace_style import WORKSPACE_PALETTES, apply_workspace_style
from dylathleen.view.qt.package_table_model import PackageColumn
from dylathleen.view.qt.view_model import PackageView
from dylathleen.view.util.translation import I18n, get_available_keys, get_locale_keys
from tests.view.package_window import PackageWindowTest


class InspectorTest(PackageWindowTest):
    def inspector_control(self, name):
        button = self.window.inspector.findChild(QWidget, name)
        return button if button is not None and not button.isHidden() else None

    def open_working_state(self):
        """Open the working state of the selected package with the mouse."""
        if self.window.inspector.state != self.window.inspector.WORKING:
            QTest.mouseClick(self.inspector_control('inspector_actions'), Qt.LeftButton)
            self.qt.processEvents()
        self.assertEqual(self.window.inspector.WORKING, self.window.inspector.state)

    def tab_walk(self, start, limit=80):
        """The widgets the Tab key reaches from the focused control before it returns to the start."""
        reached, widget = [], start
        for _ in range(limit):
            QTest.keyClick(widget, Qt.Key_Tab)
            widget = self.qt.focusWidget()
            if widget is start:
                return reached
            self.assertIsNotNone(widget, [reached_widget.objectName() for reached_widget in reached])
            reached.append(widget)
        self.fail('the Tab key did not return to the start: ' + str([reached_widget.objectName() for reached_widget in reached]))

    def card_controls(self, names):
        """The inspector and the controls of its card with these names, in this order."""
        for name in names:
            self.assertIsNotNone(self.inspector_control(name), name)
        return [self.window.inspector, *(self.inspector_control(name) for name in names)]

    def localized_window(self, locale):
        """A second window of the same manager with another locale."""
        first = self.window
        window = type(first)(I18n(*get_locale_keys(locale), *get_locale_keys('en')), first.icon_cache, first.manager,
                             first.config, first.context, first.http_client, first.logger, first.icon_app)
        self.addCleanup(window.close)
        self.addCleanup(window.stop_notifying_package_states)
        with patch.object(window.thread_warnings, 'start'):
            window.show()
        return window

    def test_overview_separates_the_last_attempt_from_the_last_complete_check(self):
        from datetime import datetime
        panel = self.full_view()
        panel.summary.last_check = datetime(2026, 12, 16, 23, 40)
        panel.summary.last_attempt = datetime(2026, 12, 19, 9, 15)
        panel.summary.attempt_states = {'snap': InventoryState.CHECKED, 'AppImage': InventoryState.FAILED}
        panel.render(force=True)
        self.qt.processEvents()
        labels = [label.text() for label in panel.widget().findChildren(WrappedLabel)]
        self.assertIn(panel.i18n['inspector.last_check'], labels)
        self.assertIn('16.12.2026 23:40', labels)
        self.assertIn(panel.i18n['inspector.last_attempt'], labels)
        self.assertIn("19.12.2026 09:15 · AppImage · " + panel.i18n['inspector.failed'], labels)
        self.assertEqual(0, panel.horizontalScrollBar().maximum())

    def test_uncheckable_installations_have_a_reason_in_the_table_and_inspector(self):
        from dylathleen.api.abstract.model import UpdateIssue
        w = self.window
        panel = self.full_view()
        app = SnapApplication(id='', name='Local', version='1', installed=True, app=True)
        app.update_issue = UpdateIssue.LOCAL_SNAP
        self.refresh_installed([app])
        panel.summary.states['snap'] = InventoryState.CHECKED
        w.table_apps.selectRow(0)
        panel.render(force=True)
        text, tip, _ = w.table_apps._version_details(w.pkgs[0])
        self.assertIn(w.i18n['check.unsupported'], text)
        self.assertIn(w.i18n['check.local_snap'], tip)
        self.assertTrue(any(w.i18n['check.local_snap'] in label.text()
                            for label in panel.widget().findChildren(WrappedLabel)))
        self.assertEqual('uncertain', panel.widget().findChild(QLabel, 'inspector_version').property('detail'))

    def test_post_upgrade_confirmation_requires_the_matching_installed_build(self):
        w = self.window
        panel = self.full_view()
        apps = [SnapApplication(id='store', name='chromium', installed=True, app=True, rev='42', version='2'),
                FlatpakApplication(id='org.demo', name='Demo', installed=True, commit='abc', version='2'),
                BinApplication('/usr/bin/sample', {'version': '2'}, False, w.i18n),
                DebGetApplication('demo', None, ('2', 'installed'), 'github', None, {}),
                AppImage(name='Image', installed=True, install_id='sample', version='2', i18n=w.i18n)]
        with patch.object(w.manager, 'get_enabled_types', return_value=set(map(type, apps))):
            for app in apps:
                with self.subTest(backend=app.get_type()):
                    target = copy(app)
                    target.latest_version = '2'
                    if isinstance(app, SnapApplication):
                        target.target_revision = '42'
                    elif isinstance(app, FlatpakApplication):
                        target.target_commit = 'abc'
                    elif isinstance(app, AppImage):
                        target.update_candidate = (None, None, SimpleNamespace(id='new'))
                        app.current_release = {'artifact_id': 'new'}
                    approved = {package_key(target): upgrade_build(target, target=True)}
                    result = SearchResult([app], None, 1)
                    result.inventory_states = {type(app): InventoryState.UNCHECKED}
                    with (patch.object(w.manager, 'read_installed', return_value=result),
                          patch.object(w, 'update_custom_actions'), patch('dylathleen.view.qt.window.notify_tray')):
                        w._finish_upgrade_selected({'success': False, 'types': {type(app)}, 'upgraded': approved,
                                                    'cancelled': True})
                        self.wait_for_action()
                    self.show_all_packages()
                    row = next(row for row in w.pkgs if row.model is app)
                    w.table_apps.selectRow(w.table_apps.model().row_for(row))

                    def tip():
                        panel.render(force=True)
                        return panel.widget().findChild(QLabel, 'version_status').toolTip()
                    self.assertEqual(w.i18n['inspector.upgraded'], tip())
                    self.assertIsNone(panel.summary.last_check)
                    self.assertEqual(InventoryState.UNCHECKED, panel.summary.states[app.get_type()])
                    field = 'rev' if isinstance(app, SnapApplication) else (
                        'commit' if isinstance(app, FlatpakApplication) else 'version')
                    if isinstance(app, AppImage):
                        field = 'current_release'
                    with patch.object(app, field, {} if isinstance(app, AppImage) else 'different'):
                        self.assertEqual(w.i18n['inspector.unverified'], tip())
                    panel.summary.states[app.get_type()] = InventoryState.INCOMPLETE
                    self.assertEqual(w.i18n['inspector.unverified'], tip())
                    panel.summary.record({'installed': [app], 'requested': {type(app)}, 'states': result.inventory_states})
                    self.assertEqual(w.i18n['inspector.unverified'], tip())
                    panel.summary.states[app.get_type()] = InventoryState.CHECKED
                    self.assertEqual(w.i18n['inspector.current'], tip())

    def test_version_glyphs_and_backend_icons_follow_live_theme(self):
        w = self.window
        panel = self.full_view()
        app = FlatpakApplication(id='test', name='Test', installed=True, version='1')
        self.refresh_installed([app])
        w.table_apps.selectRow(0)
        images = []
        for theme, colors in WORKSPACE_PALETTES.items():
            apply_workspace_style(w, theme)
            self.assertEqual(5, len(set(colors['backends'].values())))
            icon = w.table_apps.indexWidget(w.table_apps.model().index(0, PackageColumn.TYPE))
            image = icon.pixmap().toImage()
            self.assertFalse(image.isNull())
            self.assertNotIn(image, images)
            images.append(image)
            for role, state in (('current', InventoryState.CHECKED), ('uncertain', InventoryState.FAILED),
                                ('outdated', InventoryState.CHECKED)):
                app.update = role == 'outdated'
                panel.summary.states['flatpak'] = state
                panel.render(force=True)
                glyph = panel.widget().findChild(QLabel, 'version_status')
                self.assertEqual(role, panel.widget().findChild(QLabel, 'inspector_version').property('detail'))
                self.assertEqual(glyph.width(), glyph.height())
                self.assertTrue(glyph.toolTip())
                pixels = glyph.pixmap().toImage()
                self.assertEqual(pixels.width(), round(glyph.width() * glyph.devicePixelRatioF()))
                self.assertTrue(any(0 < pixels.pixelColor(x, 2).alpha() < 255 for x in range(pixels.width())))
            app.update = False

    def test_larger_font_fits_russian_overview_and_navigation(self):
        self.addCleanup(self.qt.setFont, self.qt.font())
        self.qt.setFont(QFont('DejaVu Sans', 14))
        window = self.localized_window('ru')
        window._on_work_area_changed(QRect(0, 0, 1440, 900))
        window.view_actions['full'].trigger()
        window.resize(1440, 620)
        window.installed_button.setChecked(True)
        QTest.qWait(50)
        labels = [label for label in window.inspector.widget().findChildren(QLabel)
                  if label.property('detail') in ('column', 'backend')]
        self.assertEqual(8, len(labels))
        for widget in [window.installed_button, *labels]:
            self.assertGreaterEqual(widget.width(), widget.sizeHint().width(), widget.text())
        self.assertEqual(0, window.inspector.horizontalScrollBar().maximum())

    def test_full_view_hides_row_actions_and_the_other_views_restore_them(self):
        window = self.window
        table = window.table_apps
        action_columns = (PackageColumn.INSTALLATION, PackageColumn.ACTIONS)
        app = FlatpakApplication(id='org.example.App', name='App', installed=True, version='1')
        editor = FlatpakApplication(id='org.example.Editor', name='Editor', installed=True, update=True, version='1')
        self.refresh_installed([app, editor])
        self.show_all_packages()
        self.qt.setActiveWindow(window)
        self.assertTrue(table.row_actions_visible())
        table.selectRow(1)
        info = table.indexWidget(table.model().index(1, PackageColumn.ACTIONS)).findChild(QToolButton, 'app_info')
        info.setFocus(Qt.TabFocusReason)
        self.assertIs(info, self.qt.focusWidget())
        window._on_work_area_changed(QRect(0, 0, 1600, 900))
        window.resize(1280, 620)
        window.view_actions['full'].trigger()
        self.qt.processEvents()
        self.assertFalse(table.row_actions_visible())
        for column in action_columns:
            self.assertTrue(table.isColumnHidden(column), column)
            editor_widget = table.indexWidget(table.model().index(1, column))
            self.assertFalse(editor_widget.isVisible(), column)
            self.assertFalse(editor_widget.findChild(QToolButton).isVisible(), column)
        for column in (PackageColumn.ICON, PackageColumn.LAUNCH, PackageColumn.NAME, PackageColumn.VERSION,
                       PackageColumn.DESCRIPTION, PackageColumn.PUBLISHER, PackageColumn.TYPE, PackageColumn.UPDATES):
            self.assertFalse(table.isColumnHidden(column), column)
        # The keyboard leaves the control of a hidden column for the table.
        self.assertIs(table, self.qt.focusWidget())
        self.assertTrue(window.inspector.isVisible())
        self.wait_for_fitted_columns()
        self.assertEqual(0, table.horizontalScrollBar().maximum())

        # A refreshed page keeps the editors of the hidden columns out of sight.
        self.refresh_installed([app, editor])
        self.show_all_packages()
        self.assertFalse(table.row_actions_visible())
        for column in action_columns:
            self.assertFalse(table.indexWidget(table.model().index(1, column)).isVisible(), column)

        for view in ('compact', 'normal'):
            with self.subTest(view=view):
                window.view_actions[view].trigger()
                self.qt.processEvents()
                self.assertTrue(table.row_actions_visible())
                self.assertFalse(window.inspector.isVisible())
                for column in action_columns:
                    self.assertFalse(table.isColumnHidden(column), column)
                    self.assertTrue(table.indexWidget(table.model().index(1, column)).isVisible(), column)
                self.wait_for_fitted_columns()
                self.assertEqual(0, table.horizontalScrollBar().maximum())

    def test_launch_and_update_marks_work_in_every_view(self):
        window = self.window
        table = window.table_apps
        app = FlatpakApplication(id='org.example.App', name='App', installed=True, version='1')
        editor = FlatpakApplication(id='org.example.Editor', name='Editor', installed=True, update=True,
                                    version='1', latest_version='2')
        self.refresh_installed([app, editor])
        self.show_all_packages()
        window._on_work_area_changed(QRect(0, 0, 1600, 900))
        window.resize(1280, 620)
        self.qt.setActiveWindow(window)
        rows = {pkg.model.name: row for row, pkg in enumerate(window.pkgs)}
        for view in ('normal', 'compact', 'full'):
            with self.subTest(view=view):
                window.view_actions[view].trigger()
                self.qt.processEvents()
                run = table.indexWidget(table.model().index(rows['App'], PackageColumn.LAUNCH)).findChild(
                    QToolButton, 'app_run')
                with patch.object(window, 'begin_launch_package') as launch:
                    QTest.mouseClick(run, Qt.LeftButton)
                    launch.assert_called_once_with(window.pkgs[rows['App']])
                table.setFocus()
                table.selectRow(rows['Editor'])
                marked = window.pkgs[rows['Editor']]
                self.assertTrue(marked.update_checked)
                QTest.keyClick(table, Qt.Key_Space)
                self.assertFalse(marked.update_checked)
                self.assertTrue(self.update_toggle(rows['Editor']).isChecked())
                QTest.keyClick(table, Qt.Key_Space)
                self.assertTrue(marked.update_checked)
                self.assertFalse(self.update_toggle(rows['Editor']).isChecked())
                self.update_toggle(rows['Editor']).click()
                self.assertFalse(marked.update_checked)
                self.update_toggle(rows['Editor']).click()
                self.assertTrue(marked.update_checked)
        self.assertEqual(table.LAUNCH_COLUMN_WIDTH, table.columnWidth(PackageColumn.LAUNCH))
        self.assertEqual(table.ICON_COLUMN_WIDTH, table.columnWidth(PackageColumn.ICON))

    def test_inspector_states_switch_in_place_without_side_effects(self):
        window = self.window
        panel = self.full_view()
        window.resize(1280, 560)
        pkg = FlatpakApplication(id='org.example.Editor', name='Editor', installed=True, version='1.0',
                                 latest_version='2.0', update=True, origin='flathub',
                                 ref='app/org.example.Editor/x86_64/stable', branch='stable', arch='x86_64',
                                 description='Long description. ' * 60)
        self.refresh_installed([pkg])
        self.show_all_packages()
        table = window.table_apps
        table.selectRow(0)
        active = panel.active
        self.assertEqual(panel.INFORMATIVE, panel.state)
        self.qt.processEvents()

        def geometry():
            return window.size(), window.table_apps.size(), window.geometry(), panel.geometry()

        before = geometry()
        self.assertTrue(any(label.text().startswith('Long description. ')
                            for label in panel.widget().findChildren(WrappedLabel)))
        area = panel.widget().findChild(QScrollArea, 'inspector_details')
        update = self.inspector_control('inspector_upgrade')
        position = update.mapToGlobal(update.rect().center())
        area.verticalScrollBar().setValue(area.verticalScrollBar().maximum())
        self.assertGreater(area.verticalScrollBar().value(), 0)
        self.assertEqual(position, update.mapToGlobal(update.rect().center()))
        self.assertFalse(update.visibleRegion().isEmpty())
        operations = ('upgrade_package', 'begin_show_history', 'begin_downgrade', 'begin_show_info',
                      'begin_show_screenshots', 'begin_ignore_updates', 'begin_uninstall', 'install',
                      'begin_launch_package', 'begin_execute_custom_action')
        with ExitStack() as stack:
            calls = {name: stack.enter_context(patch.object(window, name)) for name in operations}
            actions = self.inspector_control('inspector_actions')
            self.assertEqual(window.i18n['inspector.actions'], actions.text())
            position = actions.geometry()
            self.assertFalse(actions.visibleRegion().isEmpty())
            actions.setFocus(Qt.TabFocusReason)
            QTest.keyClick(actions, Qt.Key_Space)
            self.qt.processEvents()
            self.assertEqual(panel.WORKING, panel.state)
            self.assertIs(panel.active, active)
            self.assertIs(table.active_package(), active)
            self.assertEqual(geometry(), before)
            self.assertEqual(0, panel.verticalScrollBar().value())
            self.assertIsNone(self.inspector_control('inspector_actions'))
            back = self.inspector_control('inspector_back')
            self.assertEqual(window.i18n['inspector.back'], back.text())
            self.assertIs(back, self.qt.focusWidget())
            self.assertEqual(position, back.geometry())
            self.assertFalse(back.visibleRegion().isEmpty())
            labels = [label.text() for label in panel.widget().findChildren(WrappedLabel)]
            # The working state keeps what identifies the object of the operations.
            self.assertIn(pkg.name, labels)
            self.assertIn(window.i18n['installed'].capitalize(), labels)
            self.assertIn(f"Flatpak · {window.i18n['launcher.system']}", labels)
            self.assertEqual(2, len(panel.widget().findChildren(WrappedLabel, 'inspector_version')))
            self.assertTrue(any(text.startswith('Long description. ') for text in labels))
            self.assertIsNotNone(self.inspector_control('inspector_launch'))
            QTest.keyClick(back, Qt.Key_Return)
            self.qt.processEvents()
            self.assertEqual(panel.INFORMATIVE, panel.state)
            self.assertIs(self.inspector_control('inspector_actions'), self.qt.focusWidget())
            self.assertEqual(position, self.qt.focusWidget().geometry())
            self.assertFalse(self.qt.focusWidget().visibleRegion().isEmpty())
            self.assertEqual(2, len(panel.widget().findChildren(WrappedLabel, 'inspector_version')))
            self.assertEqual(geometry(), before)
            QTest.mouseClick(self.inspector_control('inspector_actions'), Qt.LeftButton)
            self.qt.processEvents()
            self.assertEqual(panel.WORKING, panel.state)
            QTest.mouseClick(self.inspector_control('inspector_back'), Qt.LeftButton)
            self.qt.processEvents()
            self.assertEqual(panel.INFORMATIVE, panel.state)
            self.assertIs(table.active_package(), active)
            self.assertEqual(geometry(), before)
        for name, call in calls.items():
            call.assert_not_called()

    def test_inspector_returns_to_informative_for_another_package_and_to_the_summary_without_one(self):
        window = self.window
        panel = self.full_view()

        def flatpak(scope, version='1'):
            return FlatpakApplication(id='org.example.Same', name='Same', installed=True, installation=scope,
                                      version=version)

        user, system = flatpak('user'), flatpak('system')
        image = AppImage(name='Other', installed=True, install_id='other', i18n=window.i18n)
        self.refresh_installed([user, system, image])
        table = window.table_apps

        def row_of(model):
            return table.model().row_for(next(pkg for pkg in window.pkgs_installed if pkg.model is model))

        table.selectRow(row_of(user))
        self.assertIs(panel.active.model, user)
        self.open_working_state()
        working = panel.widget()
        # Another installation of the same name is another package.
        table.selectRow(row_of(system))
        self.assertEqual(panel.INFORMATIVE, panel.state)
        self.assertIs(panel.active.model, system)
        self.assertIsNot(working, panel.widget())
        # The same package keeps the working state through a refreshed list.
        self.open_working_state()
        self.refresh_installed([flatpak('user', '2'), flatpak('system', '2'), image])
        self.assertEqual(panel.WORKING, panel.state)
        self.assertEqual('2', panel.active.model.version)
        self.refresh_installed([flatpak('system', '3')], {FlatpakApplication})
        self.assertEqual(panel.WORKING, panel.state)
        self.assertEqual('3', panel.active.model.version)
        self.assertCountEqual(['Same', 'Other'], [pkg.name for pkg in window.pkgs])

        # A package that is gone leaves the summary in the informative state.
        self.refresh_installed([], {FlatpakApplication})
        self.assertIsNone(panel.active)
        self.assertEqual(panel.INFORMATIVE, panel.state)
        self.assertIsNotNone(self.inspector_control('any_installed'))
        self.assertIsNone(self.inspector_control('inspector_back'))
        table.selectRow(row_of(image))
        self.assertIs(panel.active.model, image)
        self.open_working_state()
        self.filter_name('nothing')
        self.assertIsNone(panel.active)
        self.assertEqual(panel.INFORMATIVE, panel.state)
        self.assertIsNotNone(self.inspector_control('any_installed'))
        self.filter_name('')
        self.assertIs(panel.active.model, image)
        self.assertEqual(panel.INFORMATIVE, panel.state)
        self.assertIsNotNone(self.inspector_control('inspector_actions'))
        table.clearSelection()
        self.qt.processEvents()
        self.assertIsNone(panel.active)
        self.assertEqual(panel.INFORMATIVE, panel.state)

    def test_inspector_offers_the_applicable_operations_of_each_backend_and_state(self):
        i18n = self.window.i18n

        def offered(model):
            return [item.id for item in inspector_actions(PackageView(model, i18n), i18n)]

        app = FlatpakApplication(id='org.example.App', name='App', installed=True, update=True, version='1',
                                 latest_version='2', ref='app/org.example.App/x86_64/stable', branch='stable',
                                 arch='x86_64')
        self.assertEqual(['upgrade', 'info', 'history', 'downgrade',
                          'ignore_updates', 'configure_launch', 'change_icon', 'uninstall'], offered(app))
        app.update = False
        self.assertNotIn('upgrade', offered(app))
        app.update, app.updates_ignored = True, True
        self.assertEqual(['info', 'history', 'downgrade', 'revert_ignore_updates',
                          'configure_launch', 'change_icon', 'uninstall'], offered(app))
        runtime = FlatpakApplication(id='org.example.Platform', name='Platform', installed=True, runtime=True,
                                     ref='runtime/org.example.Platform/x86_64/24.08', pin_rules=[])
        self.assertEqual(['info', 'history', 'downgrade', 'ignore_updates',
                          'pin_runtime', 'uninstall'], offered(runtime))
        # A new runtime that only an update would install is not offered to install on its own.
        component = FlatpakApplication(id='org.example.New', name='New', update_component=True)
        self.assertEqual(['info', 'screenshots'], offered(component))
        self.assertEqual(['install', 'info', 'screenshots'],
                         offered(FlatpakApplication(id='org.example.New', name='New')))
        self.assertNotIn('info', offered(FlatpakApplication(installed=True)))

        image = AppImage(name='Image')
        self.assertEqual(['info'], offered(image))
        image.source_problem = 'catalogue_unsupported'
        self.assertEqual(['install_source', 'info'], offered(image))
        image.source_problem, image.url_download = None, 'https://example.invalid/image.AppImage'
        self.assertEqual(['install', 'info'], offered(image))
        image.url_screenshot = 'https://example.invalid/shot.png'
        self.assertEqual(['install', 'info', 'screenshots'], offered(image))
        local = AppImage(name='Local', installed=True, install_id='local', imported=True)
        self.assertEqual(['info', 'update_file', 'configure_source',
                          'configure_launch', 'change_icon', 'uninstall'], offered(local))

        snap = SnapApplication(id='sample', name='Snap', app=True, installed=True)
        self.assertEqual(['info', 'downgrade', 'ignore_updates', 'change_channel',
                          'uninstall'], offered(snap))
        snap.updates_ignored = True
        self.assertIn('revert_ignore_updates', offered(snap))
        online = SnapApplication(id='paint', name='Paint', app=True)
        self.assertEqual(['install', 'info'], offered(online))
        online.screenshots = {'shot'}
        self.assertIn('screenshots', offered(online))
        binary = BinApplication('/usr/bin/sample', {'version': '4'}, False, i18n)
        self.assertEqual(['info', 'configure_launch', 'pin', 'uninstall'],
                         offered(binary))
        deb = DebGetApplication('demo', None, ('1', 'installed'), 'github', None, {})
        self.assertEqual(['info', 'configure_launch', 'uninstall'], offered(deb))
        self.assertEqual(['info', 'screenshots'],
                         offered(DebGetApplication('demo', None, ('1', 'available'), 'github', None, {})))

    def test_menu_and_inspector_offer_the_same_package_operations(self):
        window = self.window
        self.full_view()
        app = FlatpakApplication(id='org.example.App', name='App', installed=True, update=True,
                                 ref='app/org.example.App/x86_64/stable', branch='stable', arch='x86_64')
        self.refresh_installed([app])
        table = window.table_apps
        table.selectRow(0)
        self.open_working_state()
        QTest.qWait(20)
        names = ['upgrade', 'info', 'history', 'downgrade', 'ignore_updates', 'configure_launch',
                 'change_icon', 'uninstall']
        buttons = [self.inspector_control('inspector_' + name) for name in names]
        self.assertTrue(all(button.isVisible() and not button.icon().isNull() for button in buttons))
        switch = self.inspector_control('inspector_back')
        self.assertLess(buttons[0].geometry().bottom(), switch.y())
        self.assertEqual(buttons[-1].y(), switch.y())
        self.assertGreater(buttons[-1].x(), switch.geometry().right())
        for extra in buttons[1:-1]:
            self.assertGreater(extra.mapTo(switch.parentWidget(), extra.rect().topLeft()).y(), switch.geometry().bottom())
        labels = []
        with patch.object(QMenu, 'exec_', lambda menu, pos: labels.extend(a.button.text() for a in menu.actions())):
            table.show_pkg_actions(window.pkgs[0])
        self.assertEqual([buttons[i].text() for i in (0, 2, 3, 4, 5, 6)], labels)

    def test_working_inspector_dispatches_each_operation_to_the_window_of_the_right_package(self):
        window = self.window
        self.full_view()
        app = FlatpakApplication(id='org.example.App', name='App', installed=True, update=True, version='1',
                                 latest_version='2', ref='app/org.example.App/x86_64/stable', branch='stable',
                                 arch='x86_64')
        self.refresh_installed([app])
        self.show_all_packages()
        window.table_apps.selectRow(0)
        pkg = window.pkgs[0]
        self.open_working_state()
        configure_launch = app.get_custom_actions()[0]
        methods = {'upgrade': 'upgrade_package', 'history': 'begin_show_history', 'downgrade': 'begin_downgrade',
                   'info': 'begin_show_info', 'ignore_updates': 'begin_ignore_updates',
                   'configure_launch': 'begin_execute_custom_action', 'change_icon': 'show_icon_picker',
                   'uninstall': 'begin_uninstall'}
        dialog = 'dylathleen.view.qt.package_actions.ConfirmationDialog'
        confirmations = {'downgrade': 'manage_window.apps_table.row.actions.downgrade',
                         'uninstall': 'manage_window.apps_table.row.actions.uninstall.popup.title'}
        with ExitStack() as stack:
            calls = {method: stack.enter_context(patch.object(window, method)) for method in methods.values()}
            for operation, method in methods.items():
                for confirmed in ((True, False) if operation in confirmations else (True,)):
                    with self.subTest(operation=operation, confirmed=confirmed), patch(dialog) as confirmation:
                        confirmation.return_value.ask.return_value = confirmed
                        QTest.mouseClick(self.inspector_control('inspector_' + operation), Qt.LeftButton)
                        call = calls[method]
                        if operation in confirmations:
                            self.assertEqual(window.i18n[confirmations[operation]],
                                             confirmation.call_args.kwargs['title'])
                            self.assertIn(pkg.name, confirmation.call_args.kwargs['body'])
                        else:
                            confirmation.assert_not_called()
                        if confirmed or operation not in confirmations:
                            expected = (pkg, configure_launch) if operation == 'configure_launch' else (pkg,)
                            call.assert_called_once_with(*expected)
                        else:
                            call.assert_not_called()
                        call.reset_mock()
            # Back only changes the view.
            QTest.mouseClick(self.inspector_control('inspector_back'), Qt.LeftButton)
            for call in calls.values():
                call.assert_not_called()

        # Backend actions can require their own confirmation.
        with patch.object(app, 'get_custom_actions', return_value=(
                CustomSoftwareAction('snap.action.channel.label', 'snap.action.channel.status', None, 'change_channel',
                                     requires_root=True,
                                     i18n_confirm_key='manage_window.apps_table.row.actions.downgrade.popup.body'),)):
            self.refresh_installed([app])
            self.show_all_packages()
            window.table_apps.selectRow(0)
            pkg = window.pkgs[0]
            self.open_working_state()
            action = app.get_custom_actions()[0]
            with patch.object(window, 'begin_execute_custom_action') as execute, patch(dialog) as confirmation:
                confirmation.return_value.ask.return_value = False
                QTest.mouseClick(self.inspector_control('inspector_change_channel'), Qt.LeftButton)
                execute.assert_not_called()
                self.assertEqual(window.i18n['snap.action.channel.label'], confirmation.call_args.kwargs['title'])
                self.assertIn(app.name, confirmation.call_args.kwargs['body'])
                confirmation.return_value.ask.return_value = True
                QTest.mouseClick(self.inspector_control('inspector_change_channel'), Qt.LeftButton)
                execute.assert_called_once_with(pkg, action)

    def test_catalogue_installation_confirms_trust_and_preserves_row_actions(self):
        window = self.window
        self.full_view()
        dialog = 'dylathleen.view.qt.package_actions.ConfirmationDialog'

        self.search_catalogue('new', new=[FlatpakApplication(id='org.example.New', name='New'),
                                          SnapApplication(id='trusted', name='Trusted', app=True,
                                                          verified_publisher=True)])
        window.table_apps.selectRow(0)
        with patch.object(window, 'install') as install, patch(dialog) as confirmation:
            confirmation.return_value.ask.return_value = False
            self.open_working_state()
            QTest.mouseClick(self.inspector_control('inspector_install'), Qt.LeftButton)
            install.assert_not_called()
            self.assertEqual(MessageType.WARNING, confirmation.call_args.kwargs['confirmation_icon_type'])
            self.assertIn(window.i18n['action.install.unverified.warning'].split('.')[0],
                          confirmation.call_args.kwargs['body'])
            self.assertEqual(window.i18n['manage_window.apps_table.row.actions.install.popup.title'],
                             confirmation.call_args.kwargs['title'])
        window.table_apps.selectRow(1)
        with patch.object(window, 'install') as install, patch(dialog) as confirmation:
            confirmation.return_value.ask.return_value = True
            self.open_working_state()
            QTest.mouseClick(self.inspector_control('inspector_install'), Qt.LeftButton)
            install.assert_called_once_with(window.pkgs[1])
            self.assertEqual(MessageType.INFO, confirmation.call_args.kwargs['confirmation_icon_type'])
            self.assertNotIn('unverified', confirmation.call_args.kwargs['body'])

        # The table controls and the row menu of the views without an inspector ask the same way.
        window.view_actions['normal'].trigger()
        self.qt.processEvents()
        table = window.table_apps
        row = table.model().row_for(window.pkgs[1])
        with patch.object(window, 'install') as install, patch(dialog) as confirmation:
            confirmation.return_value.ask.return_value = True
            QTest.mouseClick(table.indexWidget(table.model().index(row, PackageColumn.INSTALLATION)).findChild(
                QToolButton, 'bt_install'), Qt.LeftButton)
            install.assert_called_once_with(window.pkgs[1])
            self.assertEqual(MessageType.INFO, confirmation.call_args.kwargs['confirmation_icon_type'])

    def _context_menu(self, trigger, row, choose=None):
        table = self.window.table_apps
        labels = []

        def capture(menu, pos):
            for action in menu.actions():
                labels.append(action.button.text())
                if labels[-1] == choose:
                    action.trigger()

        queue = select_upgrade_targets(self.window.matched_packages)
        with patch.object(QMenu, 'exec_', capture):
            if trigger == 'mouse':
                index = table.model().index(row, PackageColumn.NAME)
                point = table.visualRect(index).center()
                viewport = table.viewport()
                QTest.mouseClick(viewport, Qt.RightButton, pos=point)
                self.qt.sendEvent(viewport, QContextMenuEvent(QContextMenuEvent.Mouse, point,
                                                               viewport.mapToGlobal(point)))
            elif trigger == 'menu':
                QTest.keyClick(table, Qt.Key_Menu)
            else:
                # Qt 5's keyClick with Shift leaves the modifier active for later row selections.
                QTest.keyPress(table, Qt.Key_F10, Qt.ShiftModifier)
                QTest.keyRelease(table, Qt.Key_F10)
        self.assertEqual(queue, select_upgrade_targets(self.window.matched_packages))
        return labels

    def _install_three_updates(self):
        self.full_view()
        self.refresh_installed([FlatpakApplication(id=f'org.example.{name}', name=name, installed=True,
                                                   update=True, version='1', latest_version='2',
                                                   ref=f'app/org.example.{name}/x86_64/stable',
                                                   arch='x86_64', branch='stable') for name in 'ABC'])
        self.assertEqual(3, len(select_upgrade_targets(self.window.matched_packages)))
        table = self.window.table_apps
        first = table.model().index(0, PackageColumn.NAME)
        table.selectionModel().setCurrentIndex(first, QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows)

    def test_single_row_context_menu_ignores_update_marks(self):
        self._install_three_updates()
        window = self.window
        table = window.table_apps
        row = table.active_package()
        expected = [item.label for item in inspector_actions(row, window.i18n)]
        for state in ('default', 'explicit', 'hidden'):
            if state == 'explicit':
                self.update_toggle(2).click()
                self.assertEqual('Update (2)', self.inspector_control('batch_upgrade').text())
            elif state == 'hidden':
                table.setColumnHidden(PackageColumn.UPDATES, True)
            for trigger in ('mouse', 'menu', 'shift-f10'):
                with self.subTest(state=state, trigger=trigger), patch.object(window, 'show_icon_picker') as picker:
                    labels = self._context_menu(trigger, 0, window.i18n['icons.change'])
                    self.assertEqual(expected, labels)
                    picker.assert_called_once_with(row)
                    self.assertEqual((row,), table.selected_packages())

    def test_multiple_row_context_menu_targets_only_selection_even_with_other_updates_marked(self):
        self._install_three_updates()
        table = self.window.table_apps
        self.update_toggle(1).click()
        second = table.model().index(1, PackageColumn.NAME)
        table.selectionModel().select(second, QItemSelectionModel.Select | QItemSelectionModel.Rows)
        selected = table.selected_packages()
        self.assertEqual([True, False], [row.update_checked for row in selected])
        for hidden in (False, True):
            table.setColumnHidden(PackageColumn.UPDATES, hidden)
            expected = ['Update (2)', 'Remove (2)']
            if not hidden:
                expected += ['Mark for update (1)', 'Clear update marks (1)']
            for trigger in ('mouse', 'menu', 'shift-f10'):
                with self.subTest(hidden=hidden, trigger=trigger), patch.object(self.window, '_start_upgrade') as run:
                    # A right click outside the selection must keep the original two targets.
                    self.assertEqual(expected, self._context_menu(trigger, 2, 'Update (2)'))
                    run.assert_called_once_with(selected, explicit_package=True)
                    self.assertEqual(selected, table.selected_packages())

    def test_selection_and_update_marks_limit_batch_actions(self):
        w = self.window
        table = w.table_apps
        apps = [FlatpakApplication(id=name, name=name, installed=True, update=True, version='1',
                                   latest_version='2', ref=f'app/{name}/x86_64/stable') for name in 'ABC']
        self.refresh_installed(apps)
        self.update_toggle(1).click()
        self.full_view()
        self.assertEqual('Update (2)', self.inspector_control('batch_upgrade').text())
        self.assertIsNone(self.inspector_control('batch_uninstall'))
        with patch.object(w, '_start_upgrade') as upgrade:
            self.inspector_control('batch_upgrade').click()
            self.assertEqual([apps[0], apps[2]], [row.model for row in upgrade.call_args.args[0]])
        self.inspector_control('batch_clear').click()
        self.assertFalse(any(row.update_checked for row in w.pkgs))
        self.assertTrue(all(self.update_toggle(i).isChecked() for i in range(3)))
        self.update_toggle(0).click()
        table.selectRow(0)
        index = table.model().index(1, PackageColumn.NAME)
        QTest.mouseClick(table.viewport(), Qt.LeftButton, Qt.ControlModifier, table.visualRect(index).center())
        self.assertEqual('Update (2)', self.inspector_control('batch_upgrade').text())
        self.assertEqual('Remove (2)', self.inspector_control('batch_uninstall').text())
        self.assertEqual('Mark for update (1)', self.inspector_control('batch_mark').text())
        self.assertEqual('Clear update marks (1)', self.inspector_control('batch_clear').text())
        table._mark_update(w.pkgs[2], True)
        self.inspector_control('batch_mark').click()
        self.assertTrue(all(row.update_checked for row in w.pkgs))
        self.inspector_control('batch_clear').click()
        self.assertEqual([False, False, True], [row.update_checked for row in w.pkgs])
        for mode in ('full', 'normal', 'compact'):
            w._change_view(mode)
            self.qt.processEvents()
            with patch.object(w, '_start_upgrade') as upgrade, patch.object(w, 'begin_uninstall_selected') as remove:
                def choose(menu, pos):
                    self.assertEqual(['Update (2)', 'Remove (2)', 'Mark for update (2)'],
                                     [a.button.text() for a in menu.actions()])
                    menu.actions()[0].trigger()
                    menu.actions()[1].trigger()

                with patch.object(QMenu, 'exec_', choose):
                    table._show_context_menu(index)
                self.assertEqual(apps[:2], [row.model for row in upgrade.call_args.args[0]])
                self.assertTrue(upgrade.call_args.kwargs['explicit_package'])
                remove.assert_called_once_with(tuple(apps[:2]))
            other = table.model().index(2, PackageColumn.NAME)
            QTest.mouseClick(table.viewport(), Qt.RightButton, pos=table.visualRect(other).center())
            labels = []
            with patch.object(QMenu, 'exec_', lambda menu, pos: labels.extend(a.button.text() for a in menu.actions())):
                table._show_context_menu(other)
            self.assertEqual(['Update (2)', 'Remove (2)', 'Mark for update (2)'], labels)
            self.assertEqual(2, len(table.selected_packages()))

    def test_batch_rechecks_targets_and_never_queues_individual_operations(self):
        w = self.window
        self.full_view()
        apps = [FlatpakApplication(id=name, name=name, installed=True, update=True, version='1',
                                   latest_version='2', ref=f'app/{name}/x86_64/stable') for name in 'AB']
        self.refresh_installed(apps)
        table = w.table_apps
        table.selectAll()
        with patch.object(w, '_start_upgrade') as upgrade:
            apps[0].update = False
            self.inspector_control('batch_upgrade').click()
            upgrade.assert_not_called()
        apps[1].update = False
        w.inspector.render(force=True)
        self.assertIsNone(self.inspector_control('batch_upgrade'))
        self.assertIsNone(self.inspector_control('inspector_uninstall'))
        self.assertIsNone(self.inspector_control('batch_clear'))
        self.assertIsNone(self.inspector_control('batch_mark'))

    def test_row_menu_and_uninstall_still_require_confirmation(self):
        window = self.window
        table = window.table_apps
        dialog = 'dylathleen.view.qt.package_actions.ConfirmationDialog'
        self.refresh_installed([FlatpakApplication(id='org.example.App', name='App', installed=True,
                                                   ref='app/org.example.App/x86_64/stable')])
        table.selectRow(0)
        pkg = window.pkgs[0]

        def choose(name):
            def pick():
                menu = self.qt.activePopupWidget()
                self.assertIsInstance(menu, QMenu)
                menu.setActiveAction(next(action for action in menu.actions() if action.button.objectName() == name))
                QTest.keyClick(menu, Qt.Key_Return)

            return pick

        with patch.object(window, 'begin_downgrade') as downgrade, patch(dialog) as confirmation:
            confirmation.return_value.ask.return_value = False
            QTimer.singleShot(0, choose('app_downgrade'))
            QTest.keyClick(table, Qt.Key_F10, Qt.ShiftModifier)
            downgrade.assert_not_called()
            confirmation.return_value.ask.return_value = True
            QTimer.singleShot(0, choose('app_downgrade'))
            QTest.keyClick(table, Qt.Key_F10, Qt.ShiftModifier)
            downgrade.assert_called_once_with(pkg)
        row = table.model().row_for(pkg)
        with patch.object(window, 'begin_uninstall') as uninstall, patch(dialog) as confirmation:
            confirmation.return_value.ask.return_value = False
            QTest.mouseClick(table.indexWidget(table.model().index(row, PackageColumn.INSTALLATION)).findChild(
                QToolButton, 'bt_uninstall'), Qt.LeftButton)
            uninstall.assert_not_called()
            confirmation.return_value.ask.return_value = True
            QTest.mouseClick(table.indexWidget(table.model().index(row, PackageColumn.INSTALLATION)).findChild(
                QToolButton, 'bt_uninstall'), Qt.LeftButton)
            uninstall.assert_called_once_with(pkg)

    def test_catalogue_details_target_the_selected_installation_in_all_views(self):
        window = self.window
        table = window.table_apps
        self.full_view()
        self.search_catalogue('paint', new=[SnapApplication(id='a', name='A', app=True),
                                            SnapApplication(id='b', name='B', app=True, screenshots=('shot',))])
        table.selectRow(0)
        self.open_working_state()
        self.assertIsNone(self.inspector_control('inspector_screenshots'))
        table.selectRow(1)
        self.open_working_state()
        for mode in ('full', 'normal', 'compact'):
            window.view_actions[mode].trigger()
            for name in ('info', 'screenshots'):
                with self.subTest(mode=mode, action=name), patch.object(window, 'begin_show_' + name) as call:
                    if mode == 'full':
                        button = self.inspector_control('inspector_' + name)
                    else:
                        cell = table.indexWidget(table.model().index(1, PackageColumn.ACTIONS))
                        button = cell.findChild(QToolButton, 'app_' + name)
                    self.assertTrue(button.isVisible())
                    QTest.mouseClick(button, Qt.LeftButton)
                    call.assert_called_once_with(window.pkgs[1])

    def test_inspector_launches_through_the_application_icon_in_both_states(self):
        window = self.window
        panel = self.full_view()
        runnable = SnapApplication(id='sample', name='Sample', app=True, installed=True)
        runnable.launch_state = LaunchState(LaunchCommand(('/usr/bin/snap', 'run', 'sample'), False, '/usr/bin/snap'), None)
        blocked = SnapApplication(id='blocked', name='Blocked', app=True, installed=True)
        blocked.launch_state = LaunchState(reason='launch.disabled')
        self.refresh_installed([runnable, blocked, FlatpakApplication(id='org.example.Platform', name='Platform',
                                                                       installed=True, runtime=True)])
        self.show_all_packages()
        table = window.table_apps
        rows = {pkg.model.name: row for row, pkg in enumerate(window.pkgs)}
        self.qt.setActiveWindow(window)
        table.selectRow(rows['Sample'])
        pkg = window.pkgs[rows['Sample']]
        for state in (panel.INFORMATIVE, panel.WORKING):
            with self.subTest(state=state):
                if state == panel.WORKING:
                    self.open_working_state()
                launch = self.inspector_control('inspector_launch')
                self.assertIsInstance(launch, QToolButton)
                self.assertTrue(launch.isEnabled())
                self.assertEqual((ICON_AREA, ICON_AREA), (launch.width(), launch.height()))
                self.assertEqual(f"{window.i18n['table.packages.launch']} — Sample", launch.accessibleName())
                self.assertEqual(window.i18n['action.run.tooltip'], launch.toolTip())
                launch.setFocus(Qt.TabFocusReason)
                with patch.object(window, 'begin_launch_package') as begin:
                    QTest.mouseClick(launch, Qt.LeftButton)
                    QTest.keyClick(launch, Qt.Key_Space)
                    QTest.keyClick(launch, Qt.Key_Return)
                    self.assertEqual([call.args for call in begin.call_args_list], [(pkg,)] * 3)

        # An installed application that cannot be run at the moment shows the blocked control and its reason.
        table.selectRow(rows['Blocked'])
        launch = self.inspector_control('inspector_launch')
        self.assertIsInstance(launch, QToolButton)
        self.assertFalse(launch.isEnabled())
        self.assertEqual(window.i18n['launch.disabled'], launch.toolTip())
        self.assertIsNone(table.indexWidget(table.model().index(rows['Blocked'], PackageColumn.LAUNCH)))
        with patch.object(window, 'begin_launch_package') as begin:
            QTest.mouseClick(launch, Qt.LeftButton)
            QTest.keyClick(launch, Qt.Key_Space)
            QTest.keyClick(launch, Qt.Key_Return)
            begin.assert_not_called()
        self.open_working_state()
        self.assertFalse(self.inspector_control('inspector_launch').isEnabled())

        # Launching does not apply to a runtime, to what is not installed, or to the summary.
        table.selectRow(rows['Platform'])
        self.assertIsNone(self.inspector_control('inspector_launch'))
        # The application icon is a plain label here: it shows the icon and takes neither the mouse nor the keyboard.
        icon = [label for label in panel.widget().findChildren(QLabel)
                if label.pixmap() and not label.pixmap().isNull() and label.width() == ICON_AREA]
        self.assertEqual([(ICON_AREA, ICON_AREA, Qt.NoFocus)], [(label.width(), label.height(), label.focusPolicy())
                                                                for label in icon])
        self.search_catalogue('new', new=[SnapApplication(id='new', name='New', app=True)])
        table.selectRow(0)
        self.assertIsNone(self.inspector_control('inspector_launch'))
        self.open_working_state()
        self.assertIsNone(self.inspector_control('inspector_launch'))
        table.clearSelection()
        self.qt.processEvents()
        self.assertIsNone(panel.active)
        self.assertIsNone(self.inspector_control('inspector_launch'))

    def test_inspector_controls_are_blocked_during_an_operation_and_the_keyboard_returns(self):
        window = self.window
        panel = self.full_view()
        app = FlatpakApplication(id='org.example.App', name='App', installed=True, update=True, version='1',
                                 ref='app/org.example.App/x86_64/stable', branch='stable', arch='x86_64')
        self.refresh_installed([app])
        self.show_all_packages()
        window.table_apps.selectRow(0)
        self.qt.setActiveWindow(window)
        self.open_working_state()
        controls = ('inspector_launch', 'inspector_upgrade', 'inspector_info', 'inspector_ignore_updates',
                    'inspector_configure_launch', 'inspector_change_icon', 'inspector_uninstall', 'inspector_back',
                    'inspector_actions')
        methods = ('begin_show_info', 'begin_uninstall', 'upgrade_package', 'begin_launch_package',
                   'begin_ignore_updates', 'begin_execute_custom_action', 'begin_show_history', 'show_icon_picker')
        for name in controls:
            with self.subTest(control=name):
                if name == 'inspector_actions':
                    QTest.mouseClick(self.inspector_control('inspector_back'), Qt.LeftButton)
                    self.qt.processEvents()
                self.inspector_control(name).setFocus(Qt.TabFocusReason)
                self.assertIs(self.inspector_control(name), self.qt.focusWidget())
                with ExitStack() as stack:
                    calls = [stack.enter_context(patch.object(window, method)) for method in methods]
                    window._begin_action('Test operation')
                    self.qt.processEvents()
                    self.assertFalse(panel.isEnabled())
                    for other in (name, *controls):
                        widget = self.inspector_control(other)
                        if widget is not None:
                            self.assertFalse(widget.isEnabled(), other)
                    control = self.inspector_control(name)
                    QTest.mouseClick(control, Qt.LeftButton)
                    QTest.keyClick(control, Qt.Key_Space)
                    QTest.keyClick(control, Qt.Key_Return)
                    window._finish_action()
                    self.qt.processEvents()
                    QTest.qWait(20)
                    for call in calls:
                        call.assert_not_called()
                control = self.inspector_control(name)
                self.assertTrue(control.isEnabled())
                self.assertIs(control, self.qt.focusWidget())
        self.open_working_state()
        with patch.object(window, 'begin_show_info') as info:
            QTest.mouseClick(self.inspector_control('inspector_info'), Qt.LeftButton)
            info.assert_called_once_with(panel.active)

        # The keyboard stays where the user moved it during the operation.
        refresh = window.findChild(QPushButton, 'bt_refresh')
        self.inspector_control('inspector_info').setFocus(Qt.TabFocusReason)
        window._begin_action('Test operation')
        self.qt.processEvents()
        refresh.setFocus(Qt.OtherFocusReason)
        window._finish_action()
        self.qt.processEvents()
        QTest.qWait(20)
        self.assertIs(refresh, self.qt.focusWidget())

    def test_tab_passes_from_the_table_through_the_card_controls_of_both_states(self):
        window = self.window
        panel = self.full_view()
        app = FlatpakApplication(id='org.example.App', name='App', installed=True, update=True, version='1',
                                 ref='app/org.example.App/x86_64/stable', branch='stable', arch='x86_64')
        self.refresh_installed([app])
        self.show_all_packages()
        self.qt.setActiveWindow(window)
        table = window.table_apps
        table.setFocus()
        table.selectRow(0)
        primary = ['inspector_launch', 'inspector_upgrade']
        informative = primary + ['inspector_actions', 'inspector_uninstall']
        working = primary + ['inspector_back', 'inspector_uninstall', 'inspector_info', 'inspector_history',
                             'inspector_downgrade', 'inspector_ignore_updates', 'inspector_configure_launch',
                             'inspector_change_icon']

        def row_launch():
            return table.indexWidget(table.model().index(0, PackageColumn.LAUNCH)).findChild(QToolButton, 'app_run')

        hidden = ('bt_uninstall', 'app_info', 'app_actions')

        def assert_card_starts(names):
            """Tab from the table passes the inspector, the card controls in order, then the launch control of the row."""
            walk = self.tab_walk(table)
            controls = self.card_controls(names)
            self.assertEqual(controls, walk[:len(controls)])
            # The controls of the hidden columns never take the keyboard.
            self.assertFalse(any(table.isAncestorOf(widget) and widget.objectName() in hidden for widget in walk),
                             [widget.objectName() for widget in walk])
            self.assertIs(row_launch(), walk[len(controls)])
            self.assertEqual([window.findChild(QPushButton, 'bt_upgrade')], walk[-1:])
            return walk

        table.setFocus()
        assert_card_starts(informative)
        self.open_working_state()
        table.setFocus()
        assert_card_starts(working)

        # The keyboard stays on its control through a redraw and a theme change, and the old controls leave the chain.
        self.inspector_control('inspector_info').setFocus(Qt.TabFocusReason)
        old = panel.widget()
        window._update_package_data(panel.active)
        self.qt.processEvents()
        self.assertIsNot(old, panel.widget())
        self.assertIs(self.inspector_control('inspector_info'), self.qt.focusWidget())
        chain, widget = [], table
        while True:
            chain.append(widget)
            widget = widget.nextInFocusChain()
            if widget is table:
                break
        self.assertFalse(any(old.isAncestorOf(widget) for widget in chain))
        for theme in WORKSPACE_PALETTES:
            self.inspector_control('inspector_info').setFocus(Qt.TabFocusReason)
            apply_workspace_style(window, theme)
            self.qt.processEvents()
            self.assertIs(self.inspector_control('inspector_info'), self.qt.focusWidget())
            table.setFocus()
            assert_card_starts(working)
        # The keyboard goes with the state: Actions and Back hand the focus to the control that replaces them.
        back = self.inspector_control('inspector_back')
        back.setFocus(Qt.TabFocusReason)
        QTest.keyClick(back, Qt.Key_Space)
        self.qt.processEvents()
        self.assertEqual(panel.INFORMATIVE, panel.state)
        self.assertIs(self.inspector_control('inspector_actions'), self.qt.focusWidget())
        # The Tab key continues from the focused control: past the launch control of the row and back through the table.
        walk = self.tab_walk(self.qt.focusWidget())
        self.assertEqual([self.inspector_control('inspector_uninstall'), row_launch()], walk[:2])
        self.assertEqual([table, *self.card_controls(primary)], walk[-len(primary) - 2:])
        table.setFocus()
        assert_card_starts(informative)
        # Without a selection the Tab key passes the counters of the summary.
        table.clearSelection()
        self.qt.processEvents()
        self.assertIsNone(panel.active)
        counters = [button.objectName() for button in panel.widget().findChildren(QPushButton)
                    if button.isVisible() and button.isEnabled()]
        self.assertIn('flatpak_installed', counters)
        assert_card_starts(counters)

    def test_visual_title_follows_the_selected_installation_in_table_and_card_only(self):
        panel = self.full_view()
        table = self.window.table_apps
        player = FlatpakApplication(id='com.plexamp.Plexamp', name='Plex', installed=True, version='4.13.2',
                                    ref='app/com.plexamp.Plexamp/x86_64/stable', arch='x86_64', branch='stable')
        player.application_title = 'Plexamp'
        desktop = SnapApplication(name='plex-desktop', id='desktop', installed=True, app=True, version='1.115.0')
        desktop.application_title = 'Plex Desktop'
        editor = FlatpakApplication(id='org.gnome.gedit', name='The gedit team', installed=True, version='51.1')
        editor.application_title = 'gedit'
        self.refresh_installed([player, desktop, editor])
        self.show_all_packages()
        self.wait_for_fitted_columns()
        for theme in WORKSPACE_PALETTES:
            apply_workspace_style(self.window, theme)
            for idx, row in enumerate(self.window.pkgs):
                with self.subTest(theme=theme, package=row.name):
                    table.selectRow(idx)
                    self.qt.processEvents()
                    model = row.model
                    cell = table.model().index(idx, PackageColumn.NAME)
                    self.assertEqual(model.application_title, cell.data())
                    self.assertIn(model.application_title, cell.data(Qt.ToolTipRole))
                    self.assertNotIn('The gedit team', cell.data(Qt.ToolTipRole))
                    self.assertEqual(model.name, row.name)
                    for state in (panel.INFORMATIVE, panel.WORKING):
                        panel.show_state(state)
                        self.qt.processEvents()
                        self.assertIs(panel.active.model, model)
                        titles = [label.text() for label in panel.widget().findChildren(WrappedLabel)
                                  if label.property('detail') == 'title']
                        self.assertEqual([cell.data()], titles)
                        self.assertEqual(0, panel.horizontalScrollBar().maximum())
        self.assertEqual(('Plex', 'plex-desktop', 'The gedit team'), (player.name, desktop.name, editor.name))

    def test_removal_stays_on_the_right_in_every_locale_and_without_extra_actions(self):
        panel = self.full_view()
        app = FlatpakApplication(id='org.example.App', name='App', installed=True, version='1',
                                 ref='app/org.example.App/x86_64/stable', branch='stable', arch='x86_64')
        self.refresh_installed([app])
        self.window.table_apps.selectRow(0)
        row = panel.active
        self.addCleanup(self.qt.setFont, self.qt.font())
        self.qt.setFont(QFont('DejaVu Sans', 14))
        for locale in sorted(get_available_keys()):
            panel.i18n = I18n(*get_locale_keys(locale), *get_locale_keys('en'))
            for theme in WORKSPACE_PALETTES:
                apply_workspace_style(self.window, theme)
                for state in (panel.INFORMATIVE, panel.WORKING):
                    with self.subTest(locale=locale, theme=theme, state=state):
                        panel.show_state(state)
                        self.qt.processEvents()
                        self.check_card_geometry(panel, row, None)
                        switch = self.inspector_control('inspector_actions' if state == panel.INFORMATIVE
                                                        else 'inspector_back')
                        self.assertIsNotNone(switch)
                        if locale == 'ru':
                            self.assertEqual('Управление' if state == panel.INFORMATIVE else 'Свернуть', switch.text())
                        self.assertIsNone(self.inspector_control('inspector_upgrade'))
        removal = next(op for op in inspector_actions(row, panel.i18n) if op.id == 'uninstall')
        with patch('dylathleen.view.qt.inspector.inspector_actions', return_value=[removal]):
            panel.render(force=True)
            self.qt.processEvents()
            self.assertIsNone(self.inspector_control('inspector_back'))
            self.check_card_geometry(panel, row, None)

    def test_working_inspector_fits_ru_and_en_in_every_theme_without_scrolling_sideways(self):
        long_label = 'test.long_label'
        texts = {'en': '🔕 Ignore every future update of this application and its related runtimes',
                 'ru': 'Игнорировать все будущие обновления этого приложения и связанных с ним сред выполнения'}
        first = self.window
        ru = self.localized_window('ru')
        long_action = (CustomSoftwareAction(long_label, long_label, None, 'fixture', requires_root=False,
                                            requires_confirmation=False),)
        for locale, window in (('en', first), ('ru', ru)):
            window.i18n.current[long_label] = texts[locale]
            self.addCleanup(window.i18n.current.pop, long_label, None)
            i18n = window.i18n
            packages = [
                BinApplication('/usr/bin/less', {'version': '661'}, False, i18n),
                DebGetApplication('bat', None, ('0.24', 'installed'), 'github', '0.25', {}),
                FlatpakApplication(id='org.example.Editor', name='Editor ' + 'W' * 60, installed=True,
                                   version='1.' + 'x' * 80, latest_version='2.' + 'y' * 90, update=True,
                                   origin='flathub', description='Long description. ' * 30,
                                   ref='app/org.example.Editor/x86_64/stable', branch='stable', arch='x86_64'),
                SnapApplication(id='spotify', name='spotify', installed=True, app=True, version='1.2.74'),
                AppImage(name='Local image', installed=True, install_id='local', i18n=i18n),
                FlatpakApplication(id='org.example.Platform', name='Platform', installed=True, runtime=True,
                                   version='24.08', branch='24.08',
                                   ref='runtime/org.example.Platform/x86_64/24.08', pin_rules=[]),
            ]
            with patch.object(BinApplication, 'get_custom_actions', return_value=long_action):
                self.refresh_installed(packages, window=window)
                self.show_all_packages(window)
                window._on_work_area_changed(QRect(0, 0, 1600, 900))
                window.resize(1280, 620)
                window.view_actions['full'].trigger()
                self.qt.processEvents()
                panel, table = window.inspector, window.table_apps
                self.assertTrue(panel.isVisible())
                for theme in WORKSPACE_PALETTES:
                    apply_workspace_style(window, theme)
                    for width in (1280, window.minimumSizeHint().width()):
                        window.resize(width, 620)
                        for row, pkg in enumerate(window.pkgs):
                            table.selectRow(row)
                            for state in (panel.INFORMATIVE, panel.WORKING):
                                with self.subTest(locale=locale, theme=theme, width=width, package=pkg.name,
                                                  state=state):
                                    panel.show_state(state)
                                    QTest.qWait(20)
                                    self.wait_for_fitted_columns(table)
                                    self.assertEqual(320, panel.width())
                                    self.check_card_geometry(panel, pkg, texts[locale])

    def check_card_geometry(self, panel, pkg, long_label):
        body = panel.widget()
        self.assertEqual(0, panel.horizontalScrollBar().maximum())
        self.assertLessEqual(body.width(), panel.viewport().width())
        launch = body.findChild(QToolButton, 'inspector_launch')
        if launch:
            self.assertEqual(QSize(80, 80), launch.size())
        rows = {}
        for button in body.findChildren(QPushButton):
            self.assertTrue(button.parentWidget().rect().contains(button.geometry()), button.objectName())
            self.assertFalse(button.icon().isNull())
            self.assertGreaterEqual(button.width(), button.sizeHint().width(), button.text())
            self.assertGreaterEqual(button.height(), button.fontMetrics().lineSpacing() * len(button.text().splitlines()))
            rows.setdefault((button.parentWidget(), button.y()), []).append(button)
            self.assertTrue(button.accessibleName().endswith(' — ' + pkg.name))
        trash = body.findChild(QPushButton, 'inspector_uninstall')
        switch = body.findChild(QPushButton, 'inspector_back' if panel.state == panel.WORKING else 'inspector_actions')
        if pkg.model.can_be_uninstalled():
            self.assertIsNotNone(trash)
            self.assertEqual('', trash.text())
            self.assertEqual(panel.i18n['manage_window.bt_uninstall.tip'], trash.toolTip())
            self.assertEqual(f"{panel.i18n['manage_window.apps_table.row.actions.uninstall']} — {pkg.name}",
                             trash.accessibleName())
            self.assertEqual(trash.width(), trash.height())
            self.assertEqual(body.width() - panel.MARGINS[2], trash.x() + trash.width())
            if launch:
                self.assertGreater(trash.x(), launch.mapTo(body, launch.rect().topRight()).x())
            if switch:
                self.assertEqual(panel.MARGINS[0], switch.x())
                self.assertEqual(switch.y(), trash.y())
                self.assertEqual(switch.height(), trash.height())
                self.assertEqual(8, trash.x() - switch.x() - switch.width())
        else:
            self.assertIsNone(trash)
        for cells in rows.values():
            self.assertLessEqual(len(cells), 2)
            if len(cells) == 2:
                self.assertFalse(cells[0].geometry().intersects(cells[1].geometry()))
                if trash not in cells:
                    self.assertLessEqual(abs(cells[0].width() - cells[1].width()), 1)
        if panel.state == panel.WORKING and isinstance(pkg.model, BinApplication):
            button = body.findChild(QPushButton, 'inspector_fixture')
            self.assertIn('\n', button.text())
            self.assertEqual(long_label, ' '.join(button.text().splitlines()))
            self.assertEqual(long_label, button.toolTip())
            self.assertEqual(f"{long_label} — {pkg.name}", button.accessibleName())

    def test_working_grid_keeps_two_columns_after_a_scrolled_informative_card(self):
        """The scrollbar of the informative card must not be counted twice when the grid is arranged."""
        window = self.localized_window('ru')

        def flatpak(name, description):
            return FlatpakApplication(id=f'org.example.{name}', name=name, installed=True, update=True, version='1',
                                      latest_version='2', ref=f'app/org.example.{name}/x86_64/stable', branch='stable',
                                      arch='x86_64', description=description)

        self.refresh_installed([flatpak('Viewer', 'Short description.'),
                                flatpak('Editor', 'Long description. ' * 60)], window=window)
        window._on_work_area_changed(QRect(0, 0, 1600, 900))
        window.resize(window.minimumSizeHint().width(), 640)
        window.view_actions['full'].trigger()
        panel, table = window.inspector, window.table_apps

        def working_positions(model):
            row = table.model().row_for(next(pkg for pkg in window.pkgs if pkg.model is model))
            table.selectRow(row)
            QTest.qWait(20)
            self.assertEqual(panel.INFORMATIVE, panel.state)
            scrolled = panel.widget().findChild(QScrollArea).verticalScrollBar().maximum() > 0
            QTest.mouseClick(panel.findChild(QPushButton, 'inspector_actions'), Qt.LeftButton)
            QTest.qWait(20)
            self.assertEqual(panel.WORKING, panel.state)
            trash = panel.widget().findChild(QPushButton, 'inspector_uninstall')
            upgrade = panel.widget().findChild(QPushButton, 'inspector_upgrade')
            back = panel.widget().findChild(QPushButton, 'inspector_back')
            self.assertLess(upgrade.geometry().bottom(), back.y())
            self.assertEqual(back.y(), trash.y())
            self.assertLess(back.geometry().right(), trash.x())
            self.assertEqual(upgrade.geometry().right(), trash.geometry().right())
            positions = [button.geometry() for button in panel.widget().findChildren(QPushButton)]
            QTest.mouseClick(panel.findChild(QPushButton, 'inspector_back'), Qt.LeftButton)
            return scrolled, positions

        packages = {pkg.name: pkg.model for pkg in window.pkgs_installed}
        viewer, editor = packages['Viewer'], packages['Editor']
        scrolled, short = working_positions(viewer)
        self.assertFalse(scrolled)
        scrolled, long = working_positions(editor)
        self.assertTrue(scrolled)
        self.assertEqual(short, long)
        # The other way round: the scrolled card follows the short one.
        _, short_again = working_positions(viewer)
        self.assertEqual(long, short_again)
