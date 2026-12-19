from html import escape
from math import isfinite

from PyQt5.QtCore import QRect, QSize, Qt
from PyQt5.QtGui import QPalette
from PyQt5.QtWidgets import QHBoxLayout, QPlainTextEdit, QProgressBar, QPushButton, QSizePolicy, QStyle, \
    QStyleOptionButton, QStylePainter, QVBoxLayout, QWidget

from dylathleen.api.progress import Phase, Progress, StopMode
from dylathleen.view.qt.package_table_delegate import ElidedLabel
from dylathleen.commons.view_utils import get_human_size_str


class OperationLog(QPlainTextEdit):
    HEIGHT_KEY = 'operations/log_height'

    def __init__(self, settings):
        super().__init__()
        self.settings = settings
        self.setObjectName('textarea_details')
        self.setProperty('console', 'true')
        self.setReadOnly(True)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setMinimumHeight(56)
        self.preferred_height = 160
        if settings is not None:
            try:
                height = int(settings.value(self.HEIGHT_KEY, self.preferred_height))
                if self.minimumHeight() <= height <= self.maximumHeight():
                    self.preferred_height = height
            except (TypeError, ValueError, OverflowError):
                pass

    def minimumSizeHint(self):
        return QSize(0, self.minimumHeight())

    def sizeHint(self):
        return QSize(0, self.preferred_height)


class LogDivider(QWidget):
    """Resize the log within the layout. Only a user drag changes the saved preference."""

    def __init__(self, log):
        super().__init__()
        self.log = log
        self.setObjectName('log_divider')
        self.setAttribute(Qt.WA_StyledBackground)
        self.setFixedHeight(7)
        self.setCursor(Qt.SplitVCursor)
        self._start = None

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._start = event.globalY(), self.log.height(), self.log.preferred_height

    def mouseMoveEvent(self, event):
        if self._start is not None:
            y, height, _ = self._start
            self.log.preferred_height = max(self.log.minimumHeight(), height + y - event.globalY())
            self.log.updateGeometry()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self._start is not None:
            _, height, preferred = self._start
            self._start = None
            if height == self.log.height():
                self.log.preferred_height = preferred
                self.log.updateGeometry()
                return
            self.log.preferred_height = self.log.height()
            self.log.updateGeometry()
            if self.log.settings is not None:
                self.log.settings.setValue(self.log.HEIGHT_KEY, self.log.preferred_height)
                self.log.settings.sync()


class ProgressCancelButton(QPushButton):
    TEXT_FLAGS = Qt.AlignCenter | Qt.TextWordWrap | Qt.TextShowMnemonic

    def __init__(self):
        super().__init__()
        policy = self.sizePolicy()
        policy.setHorizontalPolicy(QSizePolicy.Preferred)
        policy.setVerticalPolicy(QSizePolicy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

    def minimumSizeHint(self):
        metrics = self.fontMetrics()
        width = max((metrics.horizontalAdvance(word) for word in self.text().split()), default=0)
        option = QStyleOptionButton()
        self.initStyleOption(option)
        return self.style().sizeFromContents(QStyle.CT_PushButton, option, QSize(width, metrics.height()), self)

    def heightForWidth(self, width):
        option = QStyleOptionButton()
        self.initStyleOption(option)
        option.rect = QRect(0, 0, width, self.sizeHint().height())
        content = self.style().subElementRect(QStyle.SE_PushButtonContents, option, self)
        text_rect = self.fontMetrics().boundingRect(content, self.TEXT_FLAGS, self.text())
        return max(option.rect.height(), text_rect.height() + option.rect.height() - content.height())

    def paintEvent(self, event):
        option = QStyleOptionButton()
        self.initStyleOption(option)
        content = self.style().subElementRect(QStyle.SE_PushButtonContents, option, self)
        option.text = ''
        painter = QStylePainter(self)
        painter.drawControl(QStyle.CE_PushButton, option)
        painter.drawItemText(content, self.TEXT_FLAGS, option.palette, self.isEnabled(), self.text(), QPalette.ButtonText)


class OperationProgressPanel(QWidget):
    def __init__(self, i18n, parent=None):
        super().__init__(parent)
        self.i18n = i18n
        policy = QSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        self.current_label = self._label()
        self.current_label.setObjectName('operation_phase')
        self.current = self._bar('progress_operation_current', 7)
        self.overall_label = self._label()
        self.overall = self._bar('progress_operation_overall', 22)
        self.overall.setMinimumWidth(28)
        self.cancel = ProgressCancelButton()
        self.cancel.hide()
        self.speed = self._label(right=True)
        self.speed.setObjectName('operation_speed')
        self.quantity = self._label()
        self.position = self._label(right=True)
        self.single_quantity = self._label()
        header = QHBoxLayout()
        header.addWidget(self.current_label, 1)
        header.addWidget(self.speed)
        layout.addLayout(header)
        layout.addWidget(self.current)
        measures = QHBoxLayout()
        measures.addWidget(self.quantity, 1)
        measures.addWidget(self.position)
        layout.addLayout(measures)
        layout.addWidget(self.overall)
        bottom = QHBoxLayout()
        bottom.addWidget(self.single_quantity, 1)
        bottom.addWidget(self.overall_label, 1)
        bottom.addWidget(self.cancel)
        layout.addLayout(bottom)
        self.hide()

    @staticmethod
    def _label(right=False):
        label = ElidedLabel()
        label.setTextFormat(Qt.PlainText)
        label.setSizePolicy(QSizePolicy.Preferred if right else QSizePolicy.Ignored, QSizePolicy.Fixed)
        if right:
            label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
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

    @staticmethod
    def stop_action(progress, queue, default):
        if progress.phase == Phase.CONFIRMING or (queue and not queue.pending):
            return None
        if progress.stop_mode == StopMode.OBSERVATION:
            return 'operation.stop_observing'
        if progress.stop_mode == StopMode.AFTER_CURRENT or progress.phase == Phase.FINALIZING:
            if queue and queue.pending > (queue.active_count if queue.active_count is not None else 1):
                return 'operation.stop_queue'
            return None
        if progress.phase == Phase.AUTHORIZING:
            return None
        return default

    @staticmethod
    def _caption(widget, text):
        widget.setText(' '.join(text.split()))
        widget.setToolTip(f'<qt>{escape(text)}</qt>' if text else '')

    def render(self, progress, queue=None):
        bulk = queue is not None and queue.total > 1
        self.current.setVisible(bulk)
        self.overall_label.setVisible(bulk)
        self.quantity.setVisible(bulk)
        self.position.setVisible(bulk)
        self.single_quantity.setVisible(not bulk)
        phase = self.i18n[f'progress.phase.{progress.phase.value}']
        caption = ' · '.join(filter(None, (phase, progress.label, progress.detail)))
        self._caption(self.current_label, caption)
        label = []
        fraction = progress.fraction
        if fraction is not None:
            label.append(f'{int(fraction * 100 + 1e-8)}%')
        if progress.bytes_done is not None and progress.bytes_done >= 0:
            volume = get_human_size_str(progress.bytes_done)
            if progress.bytes_total and progress.bytes_total >= progress.bytes_done:
                limit = '≤ ' if progress.estimated_total else ''
                volume += f' / {limit}{get_human_size_str(progress.bytes_total)}'
            label.append(volume)
        rate = progress.bytes_per_second
        speed = ''
        if rate and isfinite(rate) and rate >= 1:
            speed = self.i18n['progress.speed'].format(size=get_human_size_str(rate))
        self._caption(self.speed, speed)
        self.speed.setVisible(bool(speed))
        quantity = ' · '.join(label)
        self._caption(self.quantity if bulk else self.single_quantity, quantity)
        current_bar = self.current if bulk else self.overall
        current_bar.setAccessibleName(' · '.join(filter(None, (caption, quantity, speed))))
        if fraction is None:
            current_bar.setRange(0, 0)
        else:
            current_bar.setRange(0, 1000)
            current_bar.setValue(int(fraction * 1000 + 1e-8))
        if bulk:
            start = queue.completed + 1
            end = min(queue.total, queue.completed + (queue.active_count or 1))
            index = str(start) if start == end else f'{start}–{end}'
            self.position.setText(self.i18n['progress.position'].format(index=index, total=queue.total)
                                  if queue.pending and queue.active_count != 0 else '')
            summary = self.i18n['progress.overall'].format(done=queue.processed, total=queue.total)
            self._caption(self.overall_label, summary)
            self.overall_label.setToolTip(self.queue_text(queue))
            self.overall.setAccessibleName(summary)
            part = progress.operation_fraction
            if part is not None and 0 <= part <= 1 and queue.pending and queue.active_count in (None, 1):
                self.overall.setRange(0, queue.total * 1000)
                self.overall.setValue(queue.processed * 1000 + int(part * 1000))
            else:
                self.overall.setRange(0, queue.total)
                self.overall.setValue(queue.processed)
