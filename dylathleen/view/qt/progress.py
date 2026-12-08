from html import escape

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QHBoxLayout, QLabel, QProgressBar, QPushButton, QSizePolicy, QVBoxLayout, QWidget

from dylathleen.api.progress import Phase, Progress
from dylathleen.commons.view_utils import get_human_size_str


class OperationProgressPanel(QWidget):
    def __init__(self, i18n, parent=None):
        super().__init__(parent)
        self.i18n = i18n
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.current_label = self._label()
        self.current = self._bar('progress_operation_current', 7)
        self.overall_label = self._label()
        self.overall = self._bar('progress_operation_overall', 22)
        self.cancel = QPushButton()
        self.cancel.hide()
        layout.addWidget(self.current_label)
        layout.addWidget(self.current)
        layout.addWidget(self.overall_label)
        bottom = QHBoxLayout()
        bottom.addWidget(self.overall, 1)
        bottom.addWidget(self.cancel)
        layout.addLayout(bottom)
        self.hide()

    def _label(self):
        label = QLabel()
        label.setTextFormat(Qt.PlainText)
        label.setWordWrap(True)
        label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        return label

    @staticmethod
    def _bar(name, height):
        bar = QProgressBar()
        bar.setObjectName(name)
        bar.setTextVisible(False)
        bar.setFixedHeight(height)
        return bar

    def begin(self, label):
        self.render(Progress(Phase.PREPARING, label=label))
        self.show()

    def queue_text(self, queue, final=False):
        result = self.i18n['progress.queue'].format(processed=queue.processed, total=queue.total,
                                                  ok=queue.succeeded, failed=queue.failed, skipped=queue.skipped)
        for count, key in ((queue.cancelled, 'cancelled'), (queue.unknown, 'unknown'),
                           (queue.pending if final else 0, 'pending')):
            if count:
                result += ' · ' + self.i18n[f'progress.queue.{key}'].format(count=count)
        return result

    def render(self, progress, queue=None):
        bulk = queue is not None and queue.total > 1
        self.current.setVisible(bulk)
        self.overall_label.setVisible(bulk)
        label = [progress.label, self.i18n[f'progress.phase.{progress.phase.value}'], progress.detail]
        fraction = progress.fraction
        if fraction is not None:
            label.append(f'{int(fraction * 100 + 1e-8)}%')
        if progress.bytes_done is not None:
            volume = get_human_size_str(progress.bytes_done)
            if progress.bytes_total:
                limit = '≤ ' if progress.estimated_total else ''
                volume += f' / {limit}{get_human_size_str(progress.bytes_total)}'
            label.append(volume)
        if progress.bytes_per_second is not None and progress.bytes_per_second > 0:
            label.append(self.i18n['progress.speed'].format(size=get_human_size_str(progress.bytes_per_second)))
        caption = ' · '.join(filter(None, label))
        self.current_label.setText(caption)
        self.current_label.setToolTip(f'<qt>{escape(caption)}</qt>')
        current_bar = self.current if bulk else self.overall
        current_bar.setAccessibleName(caption)
        if fraction is None:
            current_bar.setRange(0, 0)
        else:
            current_bar.setRange(0, 1000)
            current_bar.setValue(int(fraction * 1000 + 1e-8))
        if bulk:
            summary = self.queue_text(queue)
            self.overall_label.setText(summary)
            self.overall.setAccessibleName(summary)
            self.overall.setRange(0, queue.total)
            self.overall.setValue(queue.processed)
