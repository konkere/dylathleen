from PyQt5.QtCore import QPoint, Qt
from PyQt5.QtGui import QTextOption
from PyQt5.QtWidgets import QApplication, QFrame, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QShortcut, QToolButton, QVBoxLayout

from dylathleen.api.abstract.model import DependencyLink


DEPENDENCY_GLYPHS = {'uses': 'layers', 'used_by': 'layout-grid'}


class DependencyCountButton(QToolButton):
    def __init__(self, width):
        super().__init__()
        self._width_hint = width

    def sizeHint(self):
        size = super().sizeHint()
        size.setWidth(self._width_hint)
        return size

    def minimumSizeHint(self):
        return self.sizeHint()


def dependency_links(model, direction):
    if direction == 'uses':
        return model.dependencies
    if model.dependents is not None:
        return model.dependents
    runtime_apps = getattr(model, 'runtime_apps', None)
    if runtime_apps is not None:
        return tuple(DependencyLink(name, ref, scope, ()) for name, ref, scope in runtime_apps)


def dependency_directions(model):
    if not model.installed:
        return ()
    return tuple(direction for direction in DEPENDENCY_GLYPHS
                 if dependency_links(model, direction)
                 or (direction == 'used_by' and getattr(model, 'runtime', False)
                     and dependency_links(model, direction) is not None))


def dependency_object_name(direction, *, inspector=False):
    if direction == 'used_by':
        return 'inspector_runtime_apps' if inspector else 'flatpak_runtime_apps'
    return 'inspector_dependencies' if inspector else 'package_dependencies'


def dependency_count_label(tr, model, direction):
    count = len(dependency_links(model, direction))
    if direction == 'used_by' and model.dependents is None:
        return tr['flatpak.runtime.apps'].format(count)
    return f"{tr['dependency.' + direction]} · {count}"


class RuntimeUsage(QFrame):
    def __init__(self, model, tr, *, direction='used_by', parent=None, popup=False, back=None):
        super().__init__(parent, Qt.Popup | Qt.FramelessWindowHint if popup else Qt.Widget)
        self.setObjectName('runtime_usage')
        legacy = direction == 'used_by' and model.dependents is None
        title = tr['flatpak.runtime.title'] if legacy else tr['dependency.' + direction]
        self.setAccessibleName(title)
        layout = QVBoxLayout(self)
        heading = QLabel(title)
        heading.setObjectName('runtime_usage_title')
        heading.setWordWrap(True)
        layout.addWidget(heading)

        reference = getattr(model, 'ref', None) or model.name
        scope = getattr(model, 'installation', 'system')
        lines = [f'{reference} ({scope})']
        if legacy and model.extension_parents:
            lines.extend([tr['flatpak.runtime.parents'], *model.extension_parents])
        lines.append(dependency_count_label(tr, model, direction))
        links = dependency_links(model, direction)
        if links:
            for link in links:
                details = ' · '.join(tr['dependency.' + kind] for kind in link.kinds)
                name = f'{link.name} — {link.identifier}' if link.name != link.identifier else link.name
                lines.append(f'{name} ({link.scope})' + (f' · {details}' if details else ''))
        else:
            lines.append(tr['flatpak.runtime.none' if legacy else 'dependency.none'])
        if not legacy and direction == 'used_by':
            direct = {(link.identifier, link.scope) for link in links}
            indirect = [(name, ref, scope) for name, ref, scope in getattr(model, 'runtime_apps', None) or ()
                        if (ref, scope) not in direct]
            if indirect:
                lines.extend([tr['dependency.indirect'], *(f'{name} — {ref} ({scope})' for name, ref, scope in indirect)])
        if model.get_type() == 'snap':
            lines.append(tr['dependency.snap_note'])
        self.details = QPlainTextEdit('\n'.join(lines))
        self.details.setAccessibleName(title)
        self.details.setReadOnly(True)
        self.details.setWordWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        self.details.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        layout.addWidget(self.details, 1)

        actions = QHBoxLayout()
        layout.addLayout(actions)
        if back:
            button = QPushButton(tr['back'].capitalize())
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
