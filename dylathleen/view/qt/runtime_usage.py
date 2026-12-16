from PyQt5.QtCore import QPoint, Qt
from PyQt5.QtGui import QTextOption
from PyQt5.QtWidgets import QApplication, QFrame, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QShortcut, QVBoxLayout


class RuntimeUsage(QFrame):
    def __init__(self, model, tr, *, parent=None, popup=False, back=None):
        super().__init__(parent, Qt.Popup | Qt.FramelessWindowHint if popup else Qt.Widget)
        self.setObjectName('runtime_usage')
        title = tr['flatpak.runtime.title']
        self.setAccessibleName(title)
        layout = QVBoxLayout(self)
        heading = QLabel(title)
        heading.setObjectName('runtime_usage_title')
        heading.setWordWrap(True)
        layout.addWidget(heading)

        lines = [f'{model.ref} ({model.installation})']
        if model.extension_parents:
            lines.extend([tr['flatpak.runtime.parents'], *model.extension_parents])
        lines.append(tr['flatpak.runtime.apps'].format(len(model.runtime_apps)))
        if model.runtime_apps:
            lines.extend(f'{name} — {ref} ({scope})' for name, ref, scope in model.runtime_apps)
        else:
            lines.append(tr['flatpak.runtime.none'])
        self.details = QPlainTextEdit('\n'.join(lines))
        self.details.setAccessibleName(title)
        self.details.setReadOnly(True)
        self.details.setWordWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        self.details.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        layout.addWidget(self.details, 1)

        actions = QHBoxLayout()
        layout.addLayout(actions)
        if back:
            button = QPushButton(tr['inspector.back'])
            button.setObjectName('runtime_usage_back')
            button.clicked.connect(back)
            actions.addWidget(button)
        actions.addStretch()
        copy = QPushButton(tr['copy'].capitalize())
        copy.setObjectName('runtime_usage_copy')
        copy.clicked.connect(lambda: QApplication.clipboard().setText(self.details.toPlainText()))
        actions.addWidget(copy)

        if popup:
            self.setAttribute(Qt.WA_DeleteOnClose)
            QShortcut(Qt.Key_Escape, self, activated=self.close)

    def show_near(self, anchor):
        area = anchor.screen().availableGeometry()
        top = anchor.mapToGlobal(QPoint())
        below = top.y() + anchor.height()
        room_below = area.bottom() + 1 - below
        room_above = top.y() - area.top()
        height = min(320, area.height(), max(room_below, room_above))
        self.resize(min(460, area.width()), height)
        left = min(top.x(), area.right() + 1 - self.width())
        y = top.y() - self.height() if room_below < self.height() else below
        self.move(max(area.left(), left), max(area.top(), min(y, area.bottom() + 1 - self.height())))
        self.show()
        self.details.setFocus()
