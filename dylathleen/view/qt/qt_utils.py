from typing import Optional, Union

from PyQt5.QtCore import Qt, QRect, QPoint, QSize
from PyQt5.QtGui import QIcon, QPixmap
from PyQt5.QtWidgets import QWidget, QApplication, QDesktopWidget

from dylathleen.view.util import resource

desktop: Optional[QDesktopWidget] = None


def centralize(widget: QWidget, align_top_left: bool = True):
    widget_frame = widget.frameGeometry()
    screen_geometry = get_current_screen_geometry()
    widget_frame.moveCenter(screen_geometry.center())

    if align_top_left:
        widget.move(widget_frame.topLeft())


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


def fit_dialog(dialog, scroll=None):
    """Fit the initial window to its content within the current work area."""
    dialog.ensurePolished()
    for child in dialog.findChildren(QWidget):
        child.ensurePolished()
    layout = dialog.layout()
    layout.activate()
    available = dialog_work_area(dialog)
    preferred = layout.sizeHint().expandedTo(dialog.minimumSize())
    if scroll is None:
        dialog.resize(preferred.boundedTo(available))
        return

    content = scroll.widget()
    body_layout = content.layout()
    body_layout.activate()
    body_size = body_layout.totalSizeHint().expandedTo(body_layout.totalMinimumSize())
    chrome = layout.sizeHint() - scroll.sizeHint() + QSize(2 * scroll.frameWidth(), 2 * scroll.frameWidth())
    width = max(preferred.width(), body_size.width() + chrome.width())
    width = min(width, available.width())

    def height_at(width):
        wrap_height = body_layout.totalHeightForWidth(max(0, width - chrome.width()))
        return max(body_layout.totalMinimumSize().height(),
                   wrap_height if wrap_height >= 0 else body_size.height()) + chrome.height()

    height = height_at(width)
    if height > available.height():
        width = min(width + scroll.verticalScrollBar().sizeHint().width(), available.width())
        height = height_at(width - scroll.verticalScrollBar().sizeHint().width())
    if body_layout.totalMinimumSize().width() + chrome.width() > width:
        height += scroll.horizontalScrollBar().sizeHint().height()
    dialog.resize(width, min(max(preferred.height(), height), available.height()))
