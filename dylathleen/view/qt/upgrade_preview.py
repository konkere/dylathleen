from collections import Counter

from PyQt5.QtGui import QIcon
from PyQt5.QtWidgets import QCheckBox, QLabel, QScrollArea, QVBoxLayout, QWidget

from dylathleen.commons.html import description_text
from dylathleen.commons.view_utils import get_human_size_str
from dylathleen.view.qt.inspector import NAMES, WrappedLabel
from dylathleen.view.qt.qt_utils import fit_dialog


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
    return ' · '.join(fields)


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
            layout.addWidget(WrappedLabel(_target(req, tr)))
            if pkg.description:
                layout.addWidget(WrappedLabel(description_text(pkg.description)))
        else:
            counts = Counter(_backend(req.pkg) for req in requirements)
            summary = ' · '.join(f'{name}: {count}' for name, count in counts.items())
            layout.addWidget(WrappedLabel(f"{tr['action.update.label_to_upgrade'].capitalize()} "
                                          f"({len(requirements)}) · {summary}"))
            toggle = QCheckBox(tr['manage_window.checkbox.show_details'])
            layout.addWidget(toggle)
            self.details = WrappedLabel('\n'.join(_target(req, tr) for req in requirements))
            self.details.hide()
            layout.addWidget(self.details)
            toggle.toggled.connect(self._toggle)

    def _toggle(self, expanded):
        self.details.setVisible(expanded)
        self.layout().activate()
        dialog = self.window()
        scroll = dialog.findChild(QScrollArea)
        if scroll:
            fit_dialog(dialog, scroll)
