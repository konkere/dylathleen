from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from PyQt5.QtCore import QEvent, QPoint, QSettings, Qt
from PyQt5.QtGui import QMouseEvent
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QPushButton, QStyle, QStyleOptionButton

from dylathleen.api.abstract.controller import InventoryState, SearchResult
from dylathleen.api.abstract.view import MessageType
from dylathleen.api.progress import Phase, Progress, QueueProgress
from dylathleen.gems.appimage.model import AppImage
from dylathleen.gems.flatpak.model import FlatpakApplication
from dylathleen.session.updates import manual_inventory, read_state
from dylathleen.view.qt.package_table_model import PackageColumn
from dylathleen.view.qt.progress import OperationLog
from dylathleen.view.qt.workspace_style import WORKSPACE_PALETTES, apply_workspace_style
from tests.view.package_window import PackageWindowTest


class OperationAreaTest(PackageWindowTest):
    def test_refresh_button_replaces_incomplete_report_even_with_unchanged_updates(self):
        w = self.window
        refresh = w.findChild(QPushButton, 'bt_refresh')
        apps = [FlatpakApplication(id=name, name=name, installed=True, branch='stable', update=True,
                                   version='1', latest_version='2') for name in ('Alpha', 'Beta')]
        result = SearchResult(apps, None, len(apps))
        result.inventory_states = {FlatpakApplication: InventoryState.INCOMPLETE}
        with TemporaryDirectory() as folder, \
                patch('dylathleen.session.updates.active_update_directory', return_value=Path(folder)), \
                patch('dylathleen.session.updates.TRAY_CHECK_FILE', str(Path(folder) / 'marker')), \
                patch('dylathleen.session.updates.list_updates') as cli, \
                patch.object(w.manager, 'read_installed', return_value=result) as read:
            path = Path(folder) / 'report.json'
            manual_inventory(lambda: result)
            before = read_state(path)
            self.assertTrue(before['incomplete'])
            result.inventory_states[FlatpakApplication] = InventoryState.CHECKED
            with patch.object(w.manager.context.internet_checker, 'offline', False):
                refresh.click()
                self.wait_for_action()
                read.assert_called_once()
                after = read_state(path)
                self.assertEqual(before['keys'], after['keys'])
                self.assertEqual({'Flatpak': 2}, after['counts'])
                self.assertFalse(after['incomplete'])
                self.assertEqual(before['generation'] + 1, after['generation'])
                self.assertGreater(after['checked'], before['checked'])
                for kwargs in ({}, {'pkg_types': {FlatpakApplication}}, {'after_transaction': True}):
                    w.begin_refresh_packages(**kwargs)
                    self.wait_for_action()
                    self.assertEqual(after, read_state(path))
            # The test window is offline again. Explicit refresh must remain local.
            refresh.click()
            self.wait_for_action()
            self.assertEqual(after, read_state(path))
            cli.assert_not_called()

    def test_update_notification_uses_the_translated_count_position(self):
        w = self.window
        with patch.object(w, '_can_notify_user', return_value=True), patch.object(w, '_finish_action'), \
                patch('dylathleen.view.qt.window.util.notify_user') as notify, \
                patch.dict(w.i18n.current, {'notification.update_selected.success': '已成功更新 {count} 个应用'}):
            for count in (1, 3):
                w._finish_upgrade_selected(dict(types=set(), success=True, updated=count))
                notify.assert_called_with(f'已成功更新 {count} 个应用')

    def test_refresh_preserves_commands_and_restores_availability_even_on_failure(self):
        w = self.window
        self.full_view()
        packages = [AppImage(name='Local', installed=True, install_id='local', i18n=w.i18n),
                    FlatpakApplication(id='org.app', name='App', installed=True, update=True, version='1')]
        self.refresh_installed(packages)
        refresh = w.findChild(QPushButton, 'bt_refresh')
        controls = (*w._navigator_buttons, w.type_navigator, w.search_bar, w.input_name,
                    w.check_updates, w.check_apps, refresh, w.bt_upgrade)

        def positions():
            # In compact mode the footer follows the bottom of the shortened navigator.
            footer = w._navigator_buttons[1:]
            return [(c.isVisible(), c.mapTo(w, QPoint()) - QPoint(0, w.navigator.height() if c in footer else 0),
                     c.size()) for c in controls]

        for mode in ('full', 'normal', 'compact'):
            w.view_actions[mode].trigger()
            for result in (packages, None):
                with self.subTest(mode=mode, failure=result is None), patch.object(w.thread_refresh, 'start') as start:
                    QTest.qWait(20)
                    before = positions()
                    enabled = [c.isEnabled() for c in controls]
                    self.assertTrue(all(c.isVisible() for c in controls))
                    refresh.click()
                    start.assert_called_once()
                    QTest.qWait(20)
                    self.assertEqual(before, positions())
                    self.assertTrue(w.view_button.isEnabled())
                    self.assertFalse(any(c.isEnabled() for c in controls))
                    refresh.click()
                    start.assert_called_once()
                    w._finish_refresh_packages({'installed': result, 'types': None})
                    QTest.qWait(20)
                    self.assertEqual(before, positions())
                    self.assertEqual(enabled, [c.isEnabled() for c in controls])
                    self.assertEqual(2, len(w.pkgs_installed))

    def test_log_and_progress_share_space_with_the_table_in_every_mode(self):
        w = self.window
        self.full_view()
        self.refresh_installed([FlatpakApplication(id='org.app', name='App', installed=True)])
        panel = w.operation_area
        log = w.textarea_details
        progress = w.operation_progress
        for mode in ('full', 'normal', 'compact'):
            with self.subTest(mode=mode):
                w.view_actions[mode].trigger()
                self.wait_for_table_layout()
                original = w.geometry()
                idle = w.table_apps.height()
                self.assertEqual(0 if mode == 'compact' else w.navigator.width(), panel.x())
                self.assertEqual(w.width(), panel.x() + panel.width())
                self.assertEqual(w.height(), panel.y() + panel.height())
                self.assertFalse(w.log_divider.isVisible())
                self.assertFalse(progress.isVisible())
                w._begin_action('Updating')
                w._handle_console_option(True)
                w._enable_cancel_action(w.thread_update)
                w._update_action_output('line\n' * 40)
                QTest.qWait(20)
                self.assertTrue(progress.overall.isVisible())
                self.assertLess(w.table_apps.height(), idle)
                progress.render(Progress(Phase.APPLYING, label='App'), QueueProgress(4, succeeded=1))
                for busy in (True, False):
                    if not busy:
                        w._finish_action()
                    QTest.qWait(20)
                    closed = w.table_apps.height()
                    w.check_details.click()
                    QTest.qWait(20)
                    self.assertTrue(w.log_divider.isVisible())
                    self.assertTrue(log.isVisible())
                    self.assertGreaterEqual(log.viewport().height(), 4 * log.fontMetrics().lineSpacing())
                    self.assertLess(w.table_apps.height(), closed)
                    self.assertEqual(original, w.geometry())
                    self.assertGreaterEqual(w.check_details.height(), w.check_details.sizeHint().height())
                    self.assertLess(log.geometry().bottom(), w.check_details.y())
                    self.assertEqual(busy, progress.current.isVisible())
                    if busy:
                        self.assertLess(progress.geometry().bottom(), log.y())
                        self.assertTrue(progress.rect().contains(progress.cancel.geometry()))
                    if mode == 'full':
                        self.assertEqual(panel.y(), w.inspector.height())
                    w.check_details.click()
                    QTest.qWait(20)
                    self.assertFalse(w.log_divider.isVisible())
                    self.assertEqual(closed, w.table_apps.height())
                w._handle_console_option(False)
                self.wait_for_table_layout()
                self.assertEqual(idle, w.table_apps.height())

    def test_drag_persists_log_height_but_window_constraints_do_not(self):
        w = self.window
        self.full_view()
        self.refresh_installed([])
        log = w.textarea_details
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        path = str(Path(temp.name) / 'windows.ini')
        log.settings = QSettings(path, QSettings.IniFormat)
        w._handle_console_option(True)
        w.check_details.click()
        QTest.qWait(20)
        geometry = w.geometry()
        divider = w.log_divider

        def drag(delta):
            point = divider.rect().center()
            QTest.mousePress(divider, Qt.LeftButton, pos=point)
            target = point + QPoint(0, delta)
            move = QMouseEvent(QEvent.MouseMove, target, divider.mapToGlobal(target),
                               Qt.NoButton, Qt.LeftButton, Qt.NoModifier)
            self.qt.sendEvent(divider, move)
            QTest.qWait(20)
            QTest.mouseRelease(divider, Qt.LeftButton, pos=point)
            QTest.qWait(20)
            self.assertEqual(geometry, w.geometry())

        original = log.height()
        drag(-64)
        self.assertEqual(original + 64, log.height())
        w.check_details.click()
        w.check_details.click()
        QTest.qWait(20)
        self.assertEqual(original + 64, log.height())
        w.resize(w.width(), 420)
        QTest.qWait(20)
        self.assertLess(log.height(), original + 64)
        self.assertGreaterEqual(w.table_apps.viewport().height(), w.table_apps.verticalHeader().defaultSectionSize())
        w.resize(geometry.size())
        QTest.qWait(20)
        self.assertEqual(original + 64, log.height())
        restored = OperationLog(QSettings(path, QSettings.IniFormat))
        self.assertEqual(log.height(), restored.sizeHint().height())
        drag(800)
        self.assertEqual(log.minimumHeight(), log.height())
        drag(-900)
        self.assertGreaterEqual(w.table_apps.viewport().height(), w.table_apps.verticalHeader().defaultSectionSize())

    def test_post_upgrade_refresh_keeps_commands_and_error_output(self):
        w = self.window
        self.refresh_installed([FlatpakApplication(id='org.app', name='App', installed=True, update=True)])
        refresh = w.findChild(QPushButton, 'bt_refresh')
        with patch.object(w.thread_update, 'start'), patch.object(w.thread_refresh, 'start') as start, \
                patch('dylathleen.view.qt.window.notify_tray'):
            w.upgrade_selected()
            w._update_action_output('failed')
            w._finish_upgrade_selected({'types': {FlatpakApplication}, 'success': False})
            start.assert_called_once()
            self.assertTrue(refresh.isVisible())
            self.assertFalse(refresh.isEnabled())
            self.assertTrue(w.installed_button.isVisible())
            self.assertFalse(w.check_details.isVisible())
            w._finish_refresh_packages({'installed': None, 'types': None})
            self.assertTrue(refresh.isEnabled())
            self.assertTrue(w.check_details.isChecked())
            self.assertTrue(w.log_divider.isVisible())
            self.assertIn('failed', w.textarea_details.toPlainText())

    def test_opening_details_at_minimum_height_does_not_resize_the_window(self):
        w = self.window
        self.full_view()
        self.refresh_installed([])
        for mode in ('full', 'normal', 'compact'):
            with self.subTest(mode=mode):
                w.view_actions[mode].trigger()
                w.resize(1280, w.minimumSizeHint().height())
                QTest.qWait(20)
                original = w.geometry()
                w._begin_action('Updating')
                w._enable_cancel_action(w.thread_update)
                w.operation_progress.render(Progress(Phase.APPLYING), QueueProgress(2))
                w._handle_console_option(True)
                w.check_details.click()
                QTest.qWait(20)
                self.assertEqual(original, w.geometry())
                self.assertGreaterEqual(w.table_container.height(), w.table_apps.minimumHeight())
                self.assertGreaterEqual(w.textarea_details.height(), w.textarea_details.minimumHeight())
                self.assertTrue(w.operation_area.rect().contains(w.check_details.geometry()))
                w._finish_action()
                w._handle_console_option(False)

    def test_log_leaves_a_full_row_above_the_horizontal_scrollbar(self):
        w = self.window
        w.view_actions['normal'].trigger()
        w.display_limit = 1
        self.refresh_installed([FlatpakApplication(id=f'org.example.App{i}', name=f'App{i}', installed=True,
                                                   version='1', update=True) for i in range(3)])
        table = w.table_apps
        # A wide row control still needs scrolling even when headings can elide.
        table._column_hints[0][PackageColumn.ACTIONS] = 540
        w.resize(640, 420)
        w._begin_action('Updating')
        w._enable_cancel_action(w.thread_update)
        w._handle_console_option(True)
        w.operation_progress.render(Progress(Phase.APPLYING), QueueProgress(3))
        w.check_details.click()
        QTest.qWait(50)
        self.assertTrue(table.horizontalScrollBar().isVisible())
        self.assertGreaterEqual(table.viewport().height(), table.rowHeight(0))
        self.assertTrue(w.table_container.rect().contains(table.geometry()))
        w._finish_action()

    def test_open_log_survives_refresh_and_starts_clean_on_next_operation(self):
        w = self.window
        self.refresh_installed([FlatpakApplication(id='org.app', name='App', installed=True, update=True)])
        with patch.object(w.thread_update, 'start'), patch.object(w.thread_refresh, 'start'), \
                patch('dylathleen.view.qt.window.notify_tray'):
            w.upgrade_selected()
            w.check_details.click()
            w._update_action_output('first run')
            w._finish_upgrade_selected(dict(types={FlatpakApplication}, success=True, updated=1,
                                            queue=QueueProgress(1, succeeded=1)))
            self.assertTrue(w.textarea_details.isVisible())
            w._finish_refresh_packages(dict(installed=[], types=None))
            self.assertIn('Completed', w.label_status.text())
            self.assertEqual('success', w.label_status.property('tone'))
            self.assertTrue(w.operation_progress.isHidden())
            self.assertTrue(w.check_details.isChecked())
            self.assertIn('first run', w.textarea_details.toPlainText())
            w.upgrade_selected()
            self.assertEqual('', w.textarea_details.toPlainText())
            self.assertTrue(w.textarea_details.isVisible())
            w._finish_upgrade_selected(dict(types=set(), success=False, queue=QueueProgress(3, succeeded=1, failed=2)))
            self.assertIn('Partially completed', w.label_status.text())
            self.assertEqual('warning', w.label_status.property('tone'))
            self.assertIn('Failed 2', w.textarea_details.toPlainText())
            self.assertTrue(w.check_details.isVisible())

    @patch('dylathleen.view.qt.window.dialog.show_message')
    def test_backend_diagnostics_stay_in_log_and_validation_reaches_retry(self, popup):
        w = self.window
        worker = w.thread_custom_action
        worker.print('Invalid <value>')
        worker.show_message('Error', 'Invalid &lt;value&gt;', MessageType.ERROR)
        with patch('dylathleen.view.qt.window.ConfirmationDialog') as ask:
            ask.return_value.confirmed = False
            self.assertFalse(worker.request_confirmation('Edit', 'Original help'))
            self.assertIn('Invalid &lt;value&gt;', ask.call_args.kwargs['body'])
            self.assertIn('Original help', ask.call_args.kwargs['body'])
            self.assertIs(MessageType.ERROR, ask.call_args.kwargs['confirmation_icon_type'])
            worker.request_confirmation('Edit', 'Original help')
            self.assertEqual('Original help', ask.call_args.kwargs['body'])
        self.assertEqual(1, w.textarea_details.toPlainText().count('Invalid <value>'))
        w._finish_execute_custom_action(dict(success=False, action=Mock(refresh=False),
                                             error='operation.outcome_unknown'))
        self.assertIn(w.i18n['operation.outcome_unknown'], w.textarea_details.toPlainText())
        self.assertIn(w.i18n['operation.result.unknown'], w.label_status.text())
        popup.assert_not_called()

    @patch('dylathleen.view.qt.window.dialog.show_message')
    def test_launch_and_ignore_results_use_operation_area(self, popup):
        w = self.window
        self.refresh_installed([FlatpakApplication(id='org.app', name='App', installed=True, update=True)])
        row = w.pkgs_installed[0]
        with patch.object(w.thread_launch, 'start'):
            w.begin_launch_package(row)
            w.thread_launch.show_message('Error', 'Failed to launch', MessageType.ERROR)
            w._finish_launch_package(False)
        self.assertIn('Failed to launch', w.textarea_details.toPlainText())
        with patch.object(w.thread_ignore_updates, 'start'), patch.object(w, 'begin_apply_filters'), \
                patch('dylathleen.view.qt.window.notify_tray'):
            for success in (True, False):
                w.begin_ignore_updates(row)
                w.finish_ignore_updates(dict(success=success, action='ignore_updates', pkg=row))
                self.assertNotIn('Failed to launch', w.textarea_details.toPlainText())
                self.assertIn('App', w.textarea_details.toPlainText())
                outcome = 'success' if success else 'failed'
                self.assertIn(w.i18n['operation.result.' + outcome], w.label_status.text())
                self.assertEqual('success' if success else 'error', w.label_status.property('tone'))
        popup.assert_not_called()

    def test_stop_control_tracks_phases_until_the_request_is_sent(self):
        from dylathleen.api.progress import ProgressEvent, StopMode
        w = self.window
        w._begin_action('Update', worker=w.thread_update)
        w._enable_cancel_action(w.thread_update)
        button = w.bt_cancel_action

        def emit(phase, mode=None):
            w._update_process_progress(ProgressEvent(w._progress_run, Progress(phase, 'App', stop_mode=mode),
                                                     QueueProgress(2), w._progress_sequence + 1))

        emit(Phase.AUTHORIZING)
        self.assertFalse(button.isEnabled())
        self.assertTrue(button.toolTip())
        emit(Phase.APPLYING, StopMode.AFTER_CURRENT)
        self.assertEqual('Stop queue', button.text())
        emit(Phase.DOWNLOADING)
        self.assertEqual('Cancel', button.text())
        emit(Phase.WAITING, StopMode.OBSERVATION)
        self.assertEqual('Stop observing', button.text())
        with patch.object(w.thread_update, 'requestInterruption') as stop:
            button.click()
            emit(Phase.WAITING, StopMode.OBSERVATION)
            button.click()
            stop.assert_called_once()
        w._finish_action(result=dict(success=False, cancelled=True))
        self.assertIn('Observation stopped', w.label_status.text())

    def test_details_checkmark_remains_visible_during_post_transaction_refresh(self):
        w = self.window
        box = w.check_details

        def indicator_contrast():
            option = QStyleOptionButton()
            box.initStyleOption(option)
            rect = box.style().subElementRect(QStyle.SE_CheckBoxIndicator, option, box)
            # Ignore the border and measure the actual painted mark against its fill.
            image = box.grab(rect.adjusted(2, 2, -2, -2)).toImage()
            pixels = [image.pixelColor(x, y).lightness()
                      for x in range(image.width()) for y in range(image.height())]
            return max(pixels) - min(pixels)

        with patch.object(w.thread_refresh, 'start'):
            for theme in WORKSPACE_PALETTES:
                with self.subTest(theme=theme):
                    apply_workspace_style(w, theme)
                    w._begin_action('Update', worker=w.thread_update)
                    w._handle_console_option(True)
                    self.qt.processEvents()
                    self.assertTrue(box.isEnabled())
                    self.assertFalse(box.isChecked())
                    self.assertLess(indicator_contrast(), 20)
                    box.click()
                    self.assertGreater(indicator_contrast(), 80)
                    w._finish_action(result=dict(success=True))
                    w._post_transaction_failed = False
                    w.begin_refresh_packages(after_transaction=True)
                    self.qt.processEvents()
                    self.assertTrue(w.textarea_details.isVisible())
                    self.assertFalse(box.isEnabled())
                    self.assertTrue(box.isChecked())
                    disabled_checked = indicator_contrast()
                    box.setChecked(False)
                    disabled_unchecked = indicator_contrast()
                    box.setChecked(True)
                    w._finish_refresh_packages(dict(installed=[], types=None))
                    self.assertTrue(box.isEnabled())
                    self.assertTrue(box.isChecked())
                    self.assertGreater(indicator_contrast(), 80)
                    box.click()
                    self.assertLess(disabled_unchecked, 20)
                    self.assertGreater(disabled_checked, 80)
