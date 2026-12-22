from collections import Counter

from PyQt5.QtCore import QPoint, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QIcon, QPalette
from PyQt5.QtWidgets import (QApplication, QCheckBox, QFrame, QGroupBox, QHBoxLayout, QLabel,
                             QPushButton, QShortcut, QSizePolicy, QVBoxLayout, QWidget)

from dylathleen.commons.html import description_text
from dylathleen.commons.view_utils import get_human_size_str
from dylathleen.view.qt.application_icons import FileIconCheck, checked_icon
from dylathleen.view.qt.dialog import add_dialog_buttons
from dylathleen.view.qt.inspector import NAMES, WrappedLabel
from dylathleen.view.qt.package_type_list import BACKEND_GLYPHS
from dylathleen.view.qt.qt_utils import dialog_body
from dylathleen.view.qt.workspace_icons import glyph_pixmap


def _backend(pkg):
    return NAMES.get(pkg.get_type(), pkg.get_type())


def _target(req, tr, removing):
    pkg = req.pkg
    name = pkg.name
    recipe = getattr(pkg, 'deb_name', None)
    if recipe and recipe != name:
        name = f'{name} ({recipe})'
    scope = getattr(pkg, 'installation', None) or getattr(pkg, 'scope', None)
    if not scope:
        scope = {'AppImage': 'user', 'snap': 'system', 'debget': 'system'}.get(pkg.get_type())
    scope = tr['launcher.' + scope] if scope in ('user', 'system') else scope
    versions = (pkg.version or '') if removing else pkg.update_version_label(tr)
    if not removing and not versions and (pkg.version or pkg.latest_version):
        versions = f'{pkg.version or "—"} → {pkg.latest_version or "—"}'
    size = ''
    if req.required_size is not None:
        size = get_human_size_str(req.required_size, round_up=req.download_is_upper_bound)
        if req.download_is_upper_bound:
            size = f'≤ {size}'
    return name, scope, versions, size


def _target_fields(layout, req, tr, removing):
    pkg = req.pkg
    name, scope, versions, size = _target(req, tr, removing)
    details = QVBoxLayout()
    details.setSpacing(2)
    layout.addLayout(details, 1)
    details.addWidget(WrappedLabel(name, 'name'))

    backend = QHBoxLayout()
    backend.setSpacing(5)
    glyph = BACKEND_GLYPHS.get(pkg.get_type())
    if glyph:
        icon = QLabel()
        color = QApplication.palette().color(QPalette.WindowText).name()
        icon.setPixmap(glyph_pixmap(glyph, color, 16))
        backend.addWidget(icon, 0, Qt.AlignTop)
    backend.addWidget(WrappedLabel(' · '.join(filter(None, (_backend(pkg), scope))), 'muted'), 1)
    details.addLayout(backend)
    identifier = getattr(pkg, 'ref', None) or pkg.id
    if identifier and identifier != name:
        details.addWidget(WrappedLabel(identifier, 'muted'))

    if versions or size:
        measures = QVBoxLayout()
        measures.setSpacing(2)
        layout.addLayout(measures, 1)
        if versions:
            current, arrow, target = versions.partition(' → ')
            line = QHBoxLayout()
            line.setSpacing(5)
            installed = WrappedLabel(current, 'muted')
            installed.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
            line.addWidget(installed)
            if arrow:
                line.addWidget(QLabel(arrow.strip()), 0, Qt.AlignTop)
                role = 'target' if pkg.latest_version or getattr(pkg, 'target_revision', None) else 'muted'
                available = WrappedLabel(target, role)
                available.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
                line.addWidget(available)
            line.addStretch()
            measures.addLayout(line)
        if size:
            measures.addWidget(WrappedLabel(f"{tr['action.update.download_size']}: {size}", 'download'))
        measures.addStretch()


def cleanup_widgets(plans, tr):
    """Use the same opt-out and review list for single and batch removal."""
    widgets = []
    available = [item for _, item in plans if item.resources]
    if available:
        box = QCheckBox(tr['icons.cleanup'])
        box.setObjectName('icon_cleanup')
        box.setChecked(True)

        def toggle(enabled):
            for item in available:
                item.enabled = enabled

        box.toggled.connect(toggle)
        widgets.extend((box, WrappedLabel(tr['icons.cleanup.keep'], 'warning')))
    for name, item in plans:
        widgets.append(WrappedLabel(name, 'name'))
        if not item.resources:
            widgets.append(WrappedLabel(tr['icons.cleanup.unavailable'], 'warning'))
        for path in item.resources:
            widgets.append(WrappedLabel(path, 'muted'))
    return widgets


class UpgradePreviewQt(QWidget):
    def __init__(self, preview, tr):
        super().__init__()
        self.setObjectName('upgrade_preview')
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        requirements = preview.requirements
        if len(requirements) > 1:
            counts = Counter(_backend(req.pkg) for req in requirements)
            summary = ' · '.join(f'{name}: {count}' for name, count in counts.items())
            key = 'batch.to_remove' if preview.removing else 'action.update.label_to_upgrade'
            layout.addWidget(WrappedLabel(f"{tr[key].capitalize()} "
                                          f"({len(requirements)}) · {summary}", 'name'))
        if preview.download is not None:
            layout.addWidget(WrappedLabel(f"{tr['action.update.download_size']}: {preview.download}", 'download'))
        if preview.storage is not None:
            layout.addWidget(WrappedLabel(f"{tr['action.update.total_storage_size']}: {preview.storage}", 'muted'))

        self.consequences = QVBoxLayout()
        self.consequences.setSpacing(4)
        layout.addLayout(self.consequences)
        for widget in cleanup_widgets(preview.icon_cleanup, tr):
            self.consequences.addWidget(widget)
        if len(requirements) == 1:
            req, = requirements
            pkg = req.pkg
            card = self._row(layout, False)
            header = QHBoxLayout()
            card.addLayout(header)
            path = pkg.get_disk_icon_path()
            fallback = QIcon(pkg.get_type_icon_path() or '')
            if path or not fallback.isNull():
                self.image = QLabel()
                self.image.setFixedSize(40, 40)
                self.image.setAlignment(Qt.AlignCenter)
                self.image.setPixmap(fallback.pixmap(40, 40))
                header.addWidget(self.image, 0, Qt.AlignTop)
                if path:
                    self.check = FileIconCheck()
                    self.check.checked.connect(self._icon_loaded, Qt.QueuedConnection)
                    self.check.request(str(path), path)
            _target_fields(header, req, tr, preview.removing)
            if pkg.description:
                card.addWidget(WrappedLabel(description_text(pkg.description)))
        elif requirements:
            self.toggle = QCheckBox(tr['manage_window.checkbox.show_details'])
            self.toggle.setObjectName('upgrade_details_toggle')
            layout.addWidget(self.toggle)
            self.details = QWidget()
            rows = QVBoxLayout(self.details)
            rows.setContentsMargins(0, 0, 0, 0)
            rows.setSpacing(0)
            for index, req in enumerate(requirements):
                row = QHBoxLayout()
                self._row(rows, bool(index % 2)).addLayout(row)
                _target_fields(row, req, tr, preview.removing)
            self.details.hide()
            layout.addWidget(self.details)
            self.toggle.toggled.connect(self.details.setVisible)

    def _icon_loaded(self, path, image):
        pixmap = checked_icon(path, image).pixmap(40, 40)
        if not pixmap.isNull():
            self.image.setPixmap(pixmap)

    @staticmethod
    def _row(parent, alternate):
        row = QFrame()
        row.setObjectName('upgrade_target')
        row.setProperty('alternate', alternate)
        layout = QVBoxLayout(row)
        layout.setContentsMargins(8, 3, 8, 3)
        layout.setSpacing(3)
        parent.addWidget(row)
        return layout

    def add_consequence(self, widget):
        role = widget.objectName()
        if isinstance(widget, QGroupBox):
            severity = {'upgrade_warning_group': 'warning', 'upgrade_danger_group': 'danger'}.get(role, 'section')
            self.consequences.addWidget(WrappedLabel(widget.title(), severity))
            widget.setTitle('')
            widget.setObjectName('upgrade_group')
        if role not in ('upgrade_warning', 'upgrade_danger'):
            self.consequences.addWidget(widget)
            return
        frame = QFrame()
        frame.setObjectName('upgrade_notice')
        row = QHBoxLayout(frame)
        row.setContentsMargins(8, 4, 8, 4)
        glyph = QLabel('⚠')
        glyph.setObjectName(role)
        row.addWidget(glyph, 0, Qt.AlignTop)
        row.addWidget(widget, 1)
        self.consequences.addWidget(frame)


class UpgradeConfirmation(QWidget):
    """The worker waits for a single answer while the main event loop keeps running."""
    answered = pyqtSignal(bool)

    def __init__(self, request, body, widgets, tr):
        super().__init__()
        self.setCursor(Qt.ArrowCursor)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 4, 10, 6)
        content = QWidget()
        content.setObjectName('upgrade_confirmation')
        form = QVBoxLayout(content)
        form.setContentsMargins(6, 6, 6, 6)
        form.addWidget(WrappedLabel(request['title'], 'title'))
        if body:
            message = QLabel(body)
            message.setWordWrap(True)
            form.addWidget(message)
        preview = next((widget for widget in widgets if isinstance(widget, UpgradePreviewQt)), None)
        if preview is not None:
            form.addWidget(preview)
        for widget in widgets:
            if preview is None:
                form.addWidget(widget)
            elif widget is not preview:
                preview.add_consequence(widget)
        form.addStretch()
        scroll = dialog_body(self, content)
        if preview is not None and hasattr(preview, 'details'):
            def reveal_details():
                if preview.toggle.isChecked():
                    scroll.verticalScrollBar().setValue(preview.details.mapTo(content, QPoint()).y())

            reveal = QTimer(self, singleShot=True)
            reveal.timeout.connect(reveal_details)
            preview.toggle.toggled.connect(lambda expanded: reveal.start(0) if expanded else reveal.stop())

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
