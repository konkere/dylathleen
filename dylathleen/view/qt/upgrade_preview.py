from collections import Counter

from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtGui import QIcon
from PyQt5.QtWidgets import QCheckBox, QGridLayout, QHBoxLayout, QLabel, QPushButton, QShortcut, QVBoxLayout, QWidget

from dylathleen.commons.html import description_text
from dylathleen.commons.view_utils import get_human_size_str
from dylathleen.view.qt.dialog import add_dialog_buttons
from dylathleen.view.qt.inspector import NAMES, WrappedLabel
from dylathleen.view.qt.qt_utils import dialog_body


def _backend(pkg):
    return NAMES.get(pkg.get_type(), pkg.get_type())


def _target(req, tr):
    pkg = req.pkg
    name = pkg.name
    recipe = getattr(pkg, 'deb_name', None)
    if recipe and recipe != name:
        name = f'{name} ({recipe})'
    fields = [name, _backend(pkg)]
    scope = getattr(pkg, 'installation', None) or getattr(pkg, 'scope', None)
    if not scope:
        scope = {'AppImage': 'user', 'snap': 'system', 'debget': 'system'}.get(pkg.get_type())
    if scope:
        fields.append(tr['launcher.' + scope] if scope in ('user', 'system') else scope)
    versions = pkg.update_version_label(tr)
    if versions or pkg.version or pkg.latest_version:
        fields.append(versions or f'{pkg.version or "—"} → {pkg.latest_version or "—"}')
    if req.required_size is not None:
        size = get_human_size_str(req.required_size, round_up=req.download_is_upper_bound)
        fields.append(f'≤ {size}' if req.download_is_upper_bound else size)
    return fields


class UpgradePreviewQt(QWidget):
    def __init__(self, requirements, tr):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        if len(requirements) == 1:
            req, = requirements
            pkg = req.pkg
            icon = QIcon(pkg.get_disk_icon_path() or '')
            if icon.pixmap(48, 48).isNull():
                icon = QIcon(pkg.get_type_icon_path() or '')
            if not icon.isNull():
                image = QLabel()
                image.setPixmap(icon.pixmap(48, 48))
                layout.addWidget(image)
            layout.addWidget(WrappedLabel(' · '.join(_target(req, tr))))
            if pkg.description:
                layout.addWidget(WrappedLabel(description_text(pkg.description)))
        elif requirements:
            counts = Counter(_backend(req.pkg) for req in requirements)
            summary = ' · '.join(f'{name}: {count}' for name, count in counts.items())
            layout.addWidget(WrappedLabel(f"{tr['action.update.label_to_upgrade'].capitalize()} "
                                          f"({len(requirements)}) · {summary}"))
            toggle = QCheckBox(tr['manage_window.checkbox.show_details'])
            layout.addWidget(toggle)
            self.details = QWidget()
            rows = QGridLayout(self.details)
            rows.setContentsMargins(0, 0, 0, 0)
            rows.setColumnStretch(0, 2)
            rows.setColumnStretch(1, 1)
            rows.setColumnStretch(2, 2)
            for row, req in enumerate(requirements):
                name, backend, *info = _target(req, tr)
                for column, value in enumerate((name, backend, ' · '.join(info))):
                    rows.addWidget(WrappedLabel(value), row, column, Qt.AlignTop)
            self.details.hide()
            layout.addWidget(self.details)
            toggle.toggled.connect(self.details.setVisible)


class UpgradeConfirmation(QWidget):
    """The worker waits for a single answer while the main event loop keeps running."""
    answered = pyqtSignal(bool)

    def __init__(self, request, body, widgets, tr):
        super().__init__()
        self.setCursor(Qt.ArrowCursor)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        content = QWidget()
        form = QVBoxLayout(content)
        form.addWidget(WrappedLabel(request['title']))
        if body:
            message = QLabel(body)
            message.setWordWrap(True)
            form.addWidget(message)
        # Keep consequences above the expandable list, even for long queues.
        previews = [w for w in widgets if isinstance(w, UpgradePreviewQt)]
        for widget in widgets:
            if widget not in previews:
                form.addWidget(widget)
        for preview in previews:
            form.addWidget(preview)
        form.addStretch()
        dialog_body(self, content)

        buttons = QHBoxLayout()
        layout.addLayout(buttons)
        buttons.addStretch()
        accept = None
        if request.get('confirmation_button', True):
            accept = QPushButton(request['confirmation_label'] or tr['popup.button.yes'])
            accept.setObjectName('ok')
            accept.clicked.connect(lambda: self.answered.emit(True))
        cancel = QPushButton(request['deny_label'] or tr['popup.button.no'])
        cancel.setObjectName('bt_cancel')
        cancel.clicked.connect(lambda: self.answered.emit(False))
        add_dialog_buttons(buttons, cancel=cancel, confirm=accept)
        QShortcut(Qt.Key_Escape, self, activated=cancel.click)
        self.setFocusProxy(cancel)
