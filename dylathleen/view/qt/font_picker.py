"""Font selection with a separate, non-committing search field."""
from PyQt5.QtCore import QEvent, QPoint, QRect, QSortFilterProxyModel, Qt
from PyQt5.QtGui import QFontDatabase
from PyQt5.QtWidgets import QApplication, QComboBox, QFrame, QLineEdit, QListView, QSizePolicy, QVBoxLayout


class FontPicker(QComboBox):
    def __init__(self, system, current, search):
        super().__init__()
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.setFocusPolicy(Qt.StrongFocus)
        self.addItem(system)
        for family in QFontDatabase().families():
            self.addItem(family, family)
            self.setItemData(self.count() - 1, family, Qt.ToolTipRole)
        self.setCurrentIndex(max(0, self.findData(current)))

        self.popup = QFrame(self, Qt.Popup)
        self.popup.setObjectName('font_popup')
        layout = QVBoxLayout(self.popup)
        self.query = QLineEdit()
        self.query.setPlaceholderText(search)
        self.query.setAccessibleName(search)
        self.query.setClearButtonEnabled(True)
        self.query.installEventFilter(self)
        layout.addWidget(self.query)
        self.results = QListView()
        self.results.setUniformItemSizes(True)
        self.results.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOn)
        self.results.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.results.setTextElideMode(Qt.ElideRight)
        layout.addWidget(self.results)
        self.proxy = QSortFilterProxyModel(self)
        self.proxy.setSourceModel(self.model())
        self.proxy.setFilterRole(Qt.UserRole)
        self.proxy.setFilterCaseSensitivity(Qt.CaseInsensitive)
        self.results.setModel(self.proxy)
        self.query.textChanged.connect(self._filter)
        self.query.returnPressed.connect(lambda: self._choose(self.results.currentIndex()))
        self.results.clicked.connect(self._choose)
        self.results.activated.connect(self._choose)

    def _filter(self, text):
        self.proxy.setFilterFixedString(text)
        self.results.setCurrentIndex(self.proxy.index(0 if text else self.currentIndex(), 0))

    def _choose(self, index):
        if index.isValid() and self.popup.isVisible():
            row = self.proxy.mapToSource(index).row()
            self.hidePopup()
            self.setCurrentIndex(row)

    def eventFilter(self, obj, event):
        if obj is self.query and event.type() == QEvent.KeyPress and event.key() in (
                Qt.Key_Down, Qt.Key_Up, Qt.Key_PageDown, Qt.Key_PageUp):
            QApplication.sendEvent(self.results, event)
            return True
        return super().eventFilter(obj, event)

    def keyPressEvent(self, event):
        # QComboBox normally selects the first prefix match immediately.
        if event.text().isprintable() and event.text().strip() and not event.modifiers() & (
                Qt.ControlModifier | Qt.AltModifier | Qt.MetaModifier):
            self.showPopup()
            self.query.setText(event.text())
        else:
            super().keyPressEvent(event)

    def showPopup(self):
        self.query.clear()
        self._filter('')
        self.popup.ensurePolished()
        anchor = QRect(self.mapToGlobal(QPoint()), self.size())
        screen = QApplication.screenAt(anchor.center()) or self.screen()
        area = screen.availableGeometry()
        metrics = self.fontMetrics()
        width = min(area.width(), metrics.horizontalAdvance('M' * 24))
        height = min(area.height() * 2 // 3, 10 * metrics.height() + self.query.sizeHint().height() + 40)
        x = max(area.left(), min(anchor.left(), area.right() + 1 - width))
        below = anchor.bottom() + 1
        above = anchor.top() - area.top()
        room = area.bottom() + 1 - below
        if max(above, room) >= height // 2:
            height = min(height, max(above, room))
        y = below if room >= height or room >= above else anchor.top() - height
        y = max(area.top(), min(y, area.bottom() + 1 - height))
        self.popup.setGeometry(x, y, width, height)
        self.popup.show()
        self.results.scrollTo(self.results.currentIndex())
        self.query.setFocus()

    def hidePopup(self):
        self.popup.hide()
        super().hidePopup()
