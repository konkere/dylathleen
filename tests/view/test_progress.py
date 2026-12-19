from types import SimpleNamespace
from unittest import TestCase

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QApplication, QStyle, QStyleOptionButton, QVBoxLayout, QWidget

from dylathleen.api.progress import OperationQueue, Outcome, Phase, Progress, ProgressEvent, QueueProgress, StopMode
from dylathleen.gems.snap.model import SnapApplication
from dylathleen.view.qt.progress import OperationProgressPanel
from dylathleen.view.qt.workspace_style import common_style
from dylathleen.view.qt.window import ManageWindow
from dylathleen.view.util.translation import I18n, get_available_keys, get_locale_keys


class QueueProgressTest(TestCase):
    def test_outcomes_are_counted_once_and_cancelled_or_unknown_are_separate(self):
        packages = [SimpleNamespace(gem_name='flatpak', id='same', ref='app/same/x86_64/stable',
                                    installation=scope) for scope in ('user', 'system')]
        packages.extend(SimpleNamespace(gem_name='bin', id=str(i)) for i in range(5))
        queue = OperationQueue([*packages, packages[0]])
        for package, outcome in zip(packages, Outcome):
            queue.finish((package,), outcome)
        queue.finish((packages[1], packages[4]), Outcome.SUCCESS)
        result = queue.snapshot()
        self.assertEqual(QueueProgress(7, 1, 1, 1, 1, 1), result)
        self.assertEqual(3, result.processed)
        self.assertEqual(2, result.pending)

    def test_byte_measures_require_a_known_compatible_total(self):
        self.assertEqual(.5, Progress(Phase.DOWNLOADING, bytes_done=10, bytes_total=20).fraction)
        self.assertIsNone(Progress(Phase.DOWNLOADING, bytes_done=10, bytes_total=20, estimated_total=True).fraction)
        self.assertIsNone(Progress(Phase.DOWNLOADING, bytes_done=11, bytes_total=10).fraction)
        self.assertIsNone(Progress(Phase.DOWNLOADING, percent=float('nan')).fraction)

    def test_snap_instances_of_one_store_package_have_independent_outcomes(self):
        first = SnapApplication(id='store-id', name='tool', installed=True)
        second = SnapApplication(id='store-id', name='tool_other', installed=True)
        queue = OperationQueue((first, second))
        queue.finish((first,), Outcome.SUCCESS)
        queue.finish((second,), Outcome.FAILED)
        self.assertEqual(QueueProgress(2, succeeded=1, failed=1), queue.snapshot())


class ProgressPanelTest(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(['test', '-platform', 'offscreen'])

    def test_single_and_bulk_layout_fit_at_larger_font_sizes_and_long_labels(self):
        for language in sorted(get_available_keys()):
            with self.subTest(language=language):
                root = QWidget()
                root.setLayout(QVBoxLayout())
                root.setFixedSize(620, 460)
                root.layout().addStretch()
                font = root.font()
                font.setPointSize(16)
                root.setFont(font)
                style = common_style('workspace-light')
                root.setStyleSheet(style)
                i18n = I18n(language, get_locale_keys(language)[1], 'en', {})
                panel = OperationProgressPanel(i18n, root)
                root.layout().addWidget(panel)
                panel.cancel.setText(i18n['operation.stop_after_current'])
                panel.cancel.show()
                panel.begin('Длинное имя приложения ' * 4)
                root.show()
                self.app.processEvents()
                self.assertTrue(panel.current.isHidden())
                self.assertTrue(panel.overall_label.isHidden())
                self.assertEqual((0, 0), (panel.overall.minimum(), panel.overall.maximum()))
                single_height = panel.height()

                progress = Progress(Phase.DOWNLOADING, 'Длинное имя приложения ' * 4,
                                    bytes_done=250000, bytes_total=1000000)
                panel.render(progress, QueueProgress(5, 1, 1, 1))
                self.app.processEvents()
                self.assertGreater(panel.height(), single_height)
                self.assertEqual((7, 22), (panel.current.height(), panel.overall.height()))
                self.assertEqual((250, 3), (panel.current.value(), panel.overall.value()))
                self.assertIn('25%', panel.quantity.text())
                self.assertEqual(Qt.PlainText, panel.current_label.textFormat())
                for widget in (panel.current_label, panel.current, panel.overall_label, panel.overall, panel.cancel):
                    self.assertTrue(panel.rect().contains(widget.geometry()))
                self.assertGreaterEqual(panel.current_label.height(),
                                        panel.current_label.heightForWidth(panel.current_label.width()))
                self.assertLess(panel.height(), 250)
                root.close()

    def test_phase_completion_does_not_finish_queue_or_bleed_into_next_phase(self):
        i18n = I18n('en', get_locale_keys('en')[1], 'en', {})
        panel = OperationProgressPanel(i18n)
        queue = QueueProgress(2)
        panel.render(Progress(Phase.DOWNLOADING, percent=100), queue)
        self.assertEqual(1000, panel.current.value())
        self.assertEqual(0, panel.overall.value())
        panel.render(Progress(Phase.VERIFYING), queue)
        self.assertEqual((0, 0), (panel.current.minimum(), panel.current.maximum()))
        self.assertNotIn('100%', panel.quantity.text())
        panel.close()

    def test_long_stop_label_wraps_in_a_narrow_workspace(self):
        i18n = I18n('ru', get_locale_keys('ru')[1], 'en', {})
        root = QWidget()
        layout = QVBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        root.setFixedSize(185, 280)
        font = root.font()
        font.setPointSize(14)
        root.setFont(font)
        panel = OperationProgressPanel(i18n, root)
        layout.addWidget(panel)
        cancel = panel.cancel
        cancel.setText(i18n['operation.stop_after_current'])
        cancel.show()
        panel.begin('Приложение')
        root.show()
        self.addCleanup(root.close)
        self.app.processEvents()

        self.assertLess(cancel.width(), cancel.sizeHint().width())
        self.assertTrue(panel.rect().contains(cancel.geometry()))
        option = QStyleOptionButton()
        cancel.initStyleOption(option)
        content = cancel.style().subElementRect(QStyle.SE_PushButtonContents, option, cancel)
        wrapped = cancel.fontMetrics().boundingRect(content, Qt.TextWordWrap, cancel.text())
        self.assertGreater(content.height(), cancel.fontMetrics().height())
        self.assertLessEqual(wrapped.height(), content.height())

    def test_stale_worker_events_cannot_change_active_widget(self):
        run = object()
        i18n = I18n('en', get_locale_keys('en')[1], 'en', {})
        panel = OperationProgressPanel(i18n)
        window = SimpleNamespace(_progress_run=run, _progress_sequence=0, _cancellable_action=None, operation_progress=panel)
        panel.begin('Current')
        ManageWindow._update_process_progress(window, ProgressEvent(object(), Progress(Phase.APPLYING, 'Old'), None, 4))
        self.assertIn('Current', panel.current_label.text())
        ManageWindow._update_process_progress(window, ProgressEvent(run, Progress(Phase.APPLYING, 'New'), None, 2))
        self.assertIn('New', panel.current_label.text())
        ManageWindow._update_process_progress(window, ProgressEvent(run, Progress(Phase.APPLYING, 'Late'), None, 1))
        self.assertIn('New', panel.current_label.text())
        panel.close()

    def test_bulk_title_follows_current_progress_across_backends(self):
        from PyQt5.QtWidgets import QLabel

        i18n = I18n('en', get_locale_keys('en')[1], 'en', {})
        panel = OperationProgressPanel(i18n)
        run = object()
        window = SimpleNamespace(_progress_run=run, _progress_sequence=0, _cancellable_action=None,
                                 _action_label='Upgrading', _bulk_progress=False,
                                 label_status=QLabel(), operation_progress=panel)
        window._change_status = lambda title: ManageWindow._change_status(window, title)
        queue = QueueProgress(7)
        for sequence, label in enumerate(('ksnip', 'Sunflower', 'gedit, GIMP', ''), 1):
            ManageWindow._update_process_progress(window, ProgressEvent(run, Progress(Phase.APPLYING, label),
                                                                        queue, sequence))
            self.assertEqual(f"Upgrading{' ' + label if label else ''}...", window.label_status.text())
        ManageWindow._change_label_status(window, 'Stale backend status')
        self.assertEqual('Upgrading...', window.label_status.text())
        panel.close()

    def test_only_a_whole_item_measurement_advances_the_overall_bar(self):
        panel = OperationProgressPanel(I18n('ru', get_locale_keys('ru')[1], 'en', {}))
        self.addCleanup(panel.close)
        sample = Progress(Phase.DOWNLOADING, 'App', percent=90, bytes_per_second=500,
                          operation_fraction=.25)
        panel.render(sample, QueueProgress(1))
        self.assertTrue(panel.current.isHidden())
        self.assertEqual('90%', panel.single_quantity.text())
        self.assertIn('500', panel.speed.text())
        panel.render(sample, QueueProgress(4, succeeded=1, active_count=1))
        self.assertEqual('2 из 4', panel.position.text())
        self.assertEqual(.3125, panel.overall.value() / panel.overall.maximum())
        panel.render(sample, QueueProgress(4, succeeded=1, active_count=2))
        self.assertEqual('2–3 из 4', panel.position.text())
        self.assertEqual(.25, panel.overall.value() / panel.overall.maximum())
        panel.render(Progress(Phase.VERIFYING), QueueProgress(4))
        self.assertFalse(panel.speed.text())
        self.assertFalse(panel.quantity.text())

    def test_stop_queue_is_only_available_if_work_remains_after_the_active_group(self):
        stop = OperationProgressPanel.stop_action
        applying = Progress(Phase.APPLYING, stop_mode=StopMode.AFTER_CURRENT)
        for queue in (None, QueueProgress(1), QueueProgress(3, succeeded=1, active_count=2)):
            self.assertIsNone(stop(applying, queue, 'operation.cancel'))
        queue = QueueProgress(3, active_count=2)
        self.assertEqual('operation.stop_queue', stop(applying, queue, 'operation.cancel'))
        self.assertEqual('operation.cancel', stop(Progress(Phase.DOWNLOADING), queue, 'operation.cancel'))
        self.assertIsNone(stop(Progress(Phase.AUTHORIZING), queue, 'operation.cancel'))
        observing = Progress(Phase.WAITING, stop_mode=StopMode.OBSERVATION)
        self.assertEqual('operation.stop_observing', stop(observing, queue, 'operation.cancel'))

    def test_active_group_does_not_leave_measurements_after_completion(self):
        from dylathleen.view.qt.thread import AsyncAction
        worker = AsyncAction({})
        worker.prepare_progress(object())
        events = []
        worker.signal_operation_progress.connect(events.append)
        packages = [SnapApplication(id=str(i), name=str(i), installed=True) for i in range(3)]
        worker.set_operation_queue(packages)
        worker.begin_items(packages[:2])
        worker.report_progress(Progress(Phase.DOWNLOADING, percent=90, bytes_per_second=2000))
        self.assertEqual(2, events[-1].queue.active_count)
        worker.finish_items(packages[:2], Outcome.SUCCESS)
        self.assertEqual(0, events[-1].queue.active_count)
        self.assertIsNone(events[-1].current.fraction)
        self.assertIsNone(events[-1].current.bytes_per_second)
        worker.begin_items(packages[2:])
        self.assertEqual(1, events[-1].queue.active_count)
        self.assertEqual(Phase.PREPARING, events[-1].current.phase)
