from PyQt5.QtCore import QRect, QSize, Qt
from PyQt5.QtWidgets import QLayout


class FlowLayout(QLayout):
    """Keep controls in their logical order and wrap them at their preferred widths."""

    def __init__(self, parent=None, spacing=6):
        super().__init__(parent)
        self.setContentsMargins(0, 0, 0, 0)
        self.setSpacing(spacing)
        self._items = []

    def addItem(self, item):
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, index):
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index):
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._arrange(QRect(0, 0, width, 0), False)

    def minimumSize(self):
        size = QSize(0, 0)
        for item in self._items:
            if not item.isEmpty():
                size = size.expandedTo(item.minimumSize())
        return size

    def sizeHint(self):
        items = [item.sizeHint() for item in self._items if not item.isEmpty()]
        width = sum(size.width() for size in items) + self.spacing() * max(0, len(items) - 1)
        return QSize(width, max((size.height() for size in items), default=0))

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._arrange(rect, True)

    def _arrange(self, rect, place):
        spacing = self.spacing()
        rows = []
        row = []
        used_width = 0
        for item in self._items:
            if item.isEmpty():
                continue
            width = max(item.minimumSize().width(), min(rect.width(), item.sizeHint().width()))
            if row and used_width + width > rect.width():
                rows.append(row)
                row = []
                used_width = 0
            height = item.heightForWidth(width) if item.hasHeightForWidth() else item.sizeHint().height()
            row.append((item, width, height))
            used_width += width + spacing
        if row:
            rows.append(row)

        y = rect.y()
        for row in rows:
            row_height = max(height for _, _, height in row)
            if place:
                x = rect.x()
                for item, width, height in row:
                    if item.alignment() & Qt.AlignRight:
                        x = rect.right() - width + 1
                    item.setGeometry(QRect(x, y + (row_height - height) // 2, width, height))
                    x += width + spacing
            y += row_height + spacing
        return y - rect.y() - (spacing if rows else 0)
