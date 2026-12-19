from bisect import bisect_left
from contextlib import contextmanager
import gc
from typing import Optional, Union

from PyQt5.QtCore import QByteArray, QSettings, Qt, QRect, QPoint, QSize
from PyQt5.QtGui import QFont, QIcon, QPixmap
from PyQt5.QtWidgets import QWidget, QApplication, QDesktopWidget, QFrame, QScrollArea

from dylathleen.view.core.profile import get_profile
from dylathleen.view.util import resource

desktop: Optional[QDesktopWidget] = None

FONT_WEIGHTS = (QFont.Thin, QFont.ExtraLight, QFont.Light, QFont.Normal, QFont.Medium,
                QFont.DemiBold, QFont.Bold, QFont.ExtraBold, QFont.Black)


def font_weight_index(font, emphasis=0):
    weight = font.weight()
    index = min(range(len(FONT_WEIGHTS)), key=lambda index: abs(FONT_WEIGHTS[index] - weight))
    return min(len(FONT_WEIGHTS) - 1, index + emphasis)


def emphasize_font(font):
    font.setStyleName('')
    font.setWeight(FONT_WEIGHTS[font_weight_index(font, 2)])


def centralize(widget: QWidget, align_top_left: bool = True):
    widget_frame = widget.frameGeometry()
    screen_geometry = get_current_screen_geometry()
    widget_frame.moveCenter(screen_geometry.center())

    if align_top_left:
        widget.move(widget_frame.topLeft())


def window_settings() -> QSettings:
    return QSettings(str(get_profile().config_dir / "windows.ini"), QSettings.IniFormat)


def restore_window_geometry(widget: QWidget) -> bool:
    settings = window_settings()
    geometry = settings.value(widget.objectName(), type=QByteArray) if settings is not None else None
    return bool(geometry and widget.restoreGeometry(geometry))


def save_window_geometry(widget: QWidget) -> None:
    settings = window_settings()
    if settings is not None:
        settings.setValue(widget.objectName(), widget.saveGeometry())
        settings.sync()


def load_icon(path: str, width: int, height: int = None) -> QIcon:
    return QIcon(QPixmap(path).scaled(width, height if height else width, Qt.KeepAspectRatio, Qt.SmoothTransformation))


def load_resource_icon(path: str, width: int, height: int = None) -> QIcon:
    return load_icon(resource.get_path(path), width, height)


def measure_based_on_width(percent: float) -> int:
    return round(percent * QApplication.primaryScreen().size().width())


def measure_based_on_height(percent: float) -> int:
    return round(percent * QApplication.primaryScreen().size().height())


def get_current_screen_geometry(source_widget: Optional[Union[QWidget, QPoint]] = None) -> QRect:
    global desktop

    if not desktop:
        desktop = QDesktopWidget()

    current_screen_idx = desktop.screenNumber(source_widget if source_widget else desktop.cursor().pos())
    return desktop.screen(current_screen_idx).geometry()


def dialog_work_area(dialog):
    screen = QApplication.desktop().availableGeometry(dialog.cursor().pos())
    return (screen.size() - QSize(24, 48)).boundedTo(dialog.maximumSize())


@contextmanager
def no_cyclic_collection():
    """Keep the cyclic garbage collector from deleting widgets while Qt walks them.

    Qt holds a snapshot of the widgets it repolishes and calls back into Python on the way. A collection started
    from such a callback may delete a window that is still in that snapshot, and freed memory is read afterwards.
    Only the outermost walk may collect. Disable automatic collection first so that a synchronous
    Qt callback or a finalizer re-entering this guard cannot start another explicit collection.
    """
    if not gc.isenabled():
        yield
        return

    gc.disable()
    try:
        gc.collect()
        yield
    finally:
        gc.enable()


def dialog_body(dialog, content):
    """Keep the action row outside the one scrollable part of a prompt."""
    scroll = QScrollArea(dialog)
    scroll.setFrameShape(QFrame.NoFrame)
    scroll.setWidgetResizable(True)
    scroll.setWidget(content)
    dialog.layout().addWidget(scroll, 1)
    return scroll


def fit_dialog(dialog, scroll=None):
    """Fit the initial window to its content within the current work area."""
    with no_cyclic_collection():
        _fit_dialog(dialog, scroll)


def _fit_dialog(dialog, scroll):
    dialog.ensurePolished()
    for child in dialog.findChildren(QWidget):
        child.ensurePolished()
    layout = dialog.layout()
    layout.activate()
    available = dialog_work_area(dialog).boundedTo(dialog.maximumSize())
    dialog.setMinimumSize(dialog.minimumSize().boundedTo(available))
    preferred = layout.sizeHint().expandedTo(dialog.minimumSize())
    if scroll is None:
        dialog.resize(preferred.boundedTo(available))
        return

    content = scroll.widget()
    body_layout = content.layout()
    body_layout.activate()
    body_min = body_layout.totalMinimumSize().expandedTo(content.minimumSize())
    body_size = body_layout.totalSizeHint().expandedTo(body_min)
    margins = layout.contentsMargins()
    frame = 2 * scroll.frameWidth()
    horizontal_chrome = margins.left() + margins.right() + frame
    vertical_chrome = layout.sizeHint().height() - scroll.sizeHint().height() + frame
    scrollbar = scroll.verticalScrollBar().sizeHint().width()
    # Keep a form's minimum width available while Qt settles the scrollbar
    # visibility after showing a wrapped dialog.
    width = min(max(preferred.width(), body_size.width() + horizontal_chrome,
                    body_min.width() + horizontal_chrome + scrollbar + 1), available.width())

    def height_at(width, vertical_scrollbar=0):
        viewport_width = width - horizontal_chrome - vertical_scrollbar
        body_width = max(viewport_width, body_min.width())
        wrap_height = body_layout.totalHeightForWidth(body_width)
        height = max(body_min.height(), wrap_height if wrap_height >= 0 else body_size.height()) + vertical_chrome
        if body_width > viewport_width:
            height += scroll.horizontalScrollBar().sizeHint().height()
        return height

    height = height_at(width)
    if height > available.height():
        if width < available.width() and height_at(available.width()) <= available.height():
            # Widen just enough to fit the wrapped content before adding a scrollbar.
            width += bisect_left(range(width, available.width()), -available.height(), key=lambda w: -height_at(w))
            height = height_at(width)
        else:
            width = min(width + scrollbar, available.width())
            height = height_at(width, scrollbar)
    # Qt may initially measure wrapping with the vertical bar still present.
    # Leave room for that layout pass so a short prompt cannot keep the bar.
    if height <= available.height() and body_layout.hasHeightForWidth():
        height = max(height, height_at(width, scrollbar))
        # At fractional scaling Qt may round the wrapped body and viewport
        # differently. Reserve a logical pixel before clamping to the screen.
        height += 1
    dialog.resize(width, min(max(preferred.height(), height), available.height()))
    if dialog.isVisible():
        area = dialog.screen().availableGeometry()
        frame = dialog.frameGeometry()
        dialog.move(max(area.left(), min(frame.left(), area.right() - frame.width() + 1)),
                    max(area.top(), min(frame.top(), area.bottom() - frame.height() + 1)))
