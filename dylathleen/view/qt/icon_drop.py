"""Receive a single image as a draft. The source always keeps its copy."""
from pathlib import Path

from PyQt5.QtCore import QObject, QRunnable, Qt, pyqtSignal
from PyQt5.QtGui import QImage
from PyQt5.QtWidgets import QWidget

from dylathleen.commons.icon_import import import_image
from dylathleen.commons.icons import MAX_LOCAL_BYTES, MAX_SIDE
from dylathleen.view.qt.application_icons import read_file


def _local_path(mime):
    urls = mime.urls()
    if len(urls) == 1 and urls[0].isLocalFile() and not urls[0].authority():
        path = Path(urls[0].toLocalFile())
        if path.is_absolute() and path.suffix.lower() in ('.png', '.svg'):
            return path


class IconDropTarget(QWidget):
    dropped = pyqtSignal(object)

    def __init__(self):
        super().__init__()
        self.setAcceptDrops(True)

    def dragEnterEvent(self, event):
        event.ignore()
        mime = event.mimeData()
        if (self.isEnabled() and event.possibleActions() & Qt.CopyAction
                and (_local_path(mime) if mime.hasUrls() else mime.hasImage())):
            event.setDropAction(Qt.CopyAction)
            event.accept()

    def dropEvent(self, event):
        self.dragEnterEvent(event)
        if event.isAccepted():
            mime = event.mimeData()
            self.dropped.emit(_local_path(mime) if mime.hasUrls() else mime.imageData())


def read_image(payload):
    if isinstance(payload, QImage):
        if (not payload.isNull() and max(payload.width(), payload.height()) <= MAX_SIDE
                and payload.sizeInBytes() <= MAX_LOCAL_BYTES):
            return payload
    elif (isinstance(payload, Path) and payload.is_absolute() and payload.suffix.lower() in ('.png', '.svg')
          and not payload.is_symlink() and payload.is_file()):
        return import_image(read_file(payload, follow_links=False), payload.suffix.lower()[1:])


class DropResult(QObject):
    loaded = pyqtSignal(int, object)


class ReadDrop(QRunnable):
    def __init__(self, payload, generation, finished):
        super().__init__()
        self.payload = payload
        self.generation = generation
        self.finished = finished

    def run(self):
        try:
            image = read_image(self.payload)
        except (OSError, ValueError, OverflowError):
            image = None
        self.finished.loaded.emit(self.generation, image)
