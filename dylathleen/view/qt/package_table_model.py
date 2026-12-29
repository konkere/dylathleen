from enum import IntEnum
from html import escape

from PyQt5.QtCore import QAbstractTableModel, QModelIndex, Qt

from dylathleen.api.abstract.model import PackageStatus
from dylathleen.commons.html import strip_html
from dylathleen.view.qt.view_model import PackageView


class PackageColumn(IntEnum):
    ICON = 0
    LAUNCH = 1
    INSTALLED = 2
    NAME = 3
    VERSION = 4
    DESCRIPTION = 5
    PUBLISHER = 6
    TYPE = 7
    INSTALLATION = 8
    ACTIONS = 9
    UPDATES = 10


def is_installed_runtime(pkg: PackageView) -> bool:
    model = pkg.model
    return bool(model.installed and getattr(model, 'runtime', False) and model.get_type() == 'flatpak')


def can_mark_update(pkg: PackageView) -> bool:
    model = pkg.model
    return model.installed and model.update and not model.is_update_ignored() and model.can_be_updated()


class PackageTableModel(QAbstractTableModel):
    PackageRole = Qt.UserRole + 1

    def __init__(self, i18n, parent=None):
        super().__init__(parent)
        self.i18n = i18n
        self._packages: tuple[PackageView, ...] = ()
        self._rows_by_object: dict[int, int] = {}
        self._show_update_checks = False
        headers = ('name', 'version', 'description', 'publisher', 'type',
                   'table.packages.installation', 'table.packages.actions', 'updates')
        self._headers = ('', '', '', *(i18n[key].capitalize() for key in headers))

    def set_packages(self, packages, show_update_checks):
        self.beginResetModel()
        self._packages = tuple(packages)
        self._rows_by_object = {id(pkg): row for row, pkg in enumerate(self._packages)}
        self._show_update_checks = show_update_checks
        self.endResetModel()

    def row_for(self, pkg: PackageView) -> int:
        return self._rows_by_object.get(id(pkg), -1)

    def package_at(self, row: int) -> PackageView | None:
        if 0 <= row < len(self._packages):
            return self._packages[row]
        return None

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self._packages)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self._headers)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if orientation == Qt.Horizontal:
            if role == Qt.DisplayRole and 0 <= section < len(self._headers):
                return self._headers[section]
            if role in (Qt.ToolTipRole, Qt.AccessibleTextRole):
                if section == PackageColumn.ICON:
                    return self.i18n['table.packages.icon']
                if section == PackageColumn.INSTALLED:
                    return self.i18n['installed'].capitalize()
                if section == PackageColumn.LAUNCH:
                    return self.i18n['table.packages.launch']
                if 0 <= section < len(self._headers):
                    return self._headers[section]
        return super().headerData(section, orientation, role)

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        pkg = self.package_at(index.row())
        if pkg is None:
            return None
        if role == self.PackageRole:
            return pkg

        model = pkg.model
        column = index.column()
        if column == PackageColumn.INSTALLED:
            if role in (Qt.ToolTipRole, Qt.AccessibleTextRole):
                return self.i18n['installed' if model.installed else 'not_installed'].capitalize()
            if role == Qt.UserRole:
                return bool(model.installed)
        if role == Qt.DisplayRole:
            if column == PackageColumn.NAME:
                return pkg.display_name
            if column == PackageColumn.DESCRIPTION:
                if model.description is not None or not model.is_application() or model.status == PackageStatus.READY:
                    return strip_html(model.description.strip().split('\n', 1)[0]).strip() if model.description else ''
                return '...'
            if column == PackageColumn.VERSION:
                preview = model.update_version_label(self.i18n) if model.update and not model.is_update_ignored() else None
                return preview or str(model.version or '?')
            if column == PackageColumn.PUBLISHER:
                return (model.get_publisher() or '').strip() or self.i18n['unknown']
            if column == PackageColumn.TYPE:
                return pkg.get_type_label()
        elif role == Qt.ToolTipRole:
            if column == PackageColumn.LAUNCH and model.installed and not model.can_be_run():
                reason = model.get_launch_disabled_reason() or 'icon_button.tooltip.disabled'
                return self.i18n[reason]
            if column == PackageColumn.NAME:
                label = self.i18n['app.name'].lower()
                if getattr(model, 'application_title', None):
                    identity = model.name
                    if model.get_type() == 'flatpak':
                        identity = f"{model.id} · {self.i18n['launcher.' + model.installation]}"
                    return f'{label}: {pkg.display_name} ({identity})'
                return f'{label}: {model.get_name_tooltip()}' if model.get_display_name().strip() else label
            if column == PackageColumn.DESCRIPTION and model.description:
                return '<p>' + escape(model.description).replace('\n', '<br>') + '</p>'
            if column == PackageColumn.TYPE:
                return f"{self.i18n['type'].capitalize()}: {pkg.get_type_label()}"
        elif role == Qt.AccessibleTextRole and column == PackageColumn.TYPE:
            return pkg.get_type_label()
        elif role == Qt.CheckStateRole and column == PackageColumn.UPDATES and self._show_update_checks:
            if model.installed and model.update and not model.is_update_ignored():
                return Qt.Checked if pkg.update_checked else Qt.Unchecked
        return None

    def flags(self, index):
        flags = super().flags(index)
        if index.isValid() and index.column() == PackageColumn.UPDATES and self._show_update_checks:
            pkg = self.package_at(index.row())
            if pkg is not None and can_mark_update(pkg):
                flags |= Qt.ItemIsUserCheckable
        return flags

    def setData(self, index, value, role=Qt.EditRole):
        if role != Qt.CheckStateRole or value not in (Qt.Checked, Qt.Unchecked):
            return False
        if not self.flags(index) & Qt.ItemIsUserCheckable:
            return False
        pkg = self._packages[index.row()]
        checked = value == Qt.Checked
        if pkg.update_checked != checked:
            pkg.update_checked = checked
            self.dataChanged.emit(index, index, [Qt.CheckStateRole])
        return True
