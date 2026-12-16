from PyQt5.QtCore import QItemSelectionModel, QSignalBlocker, QSize, Qt
from PyQt5.QtGui import QIcon
from PyQt5.QtWidgets import QListWidget, QListWidgetItem, QSizePolicy, QStyledItemDelegate, QStyleOptionViewItem

from dylathleen.stylesheet import LIGHT
from dylathleen.view.qt.workspace_icons import glyph_icon, glyph_pixmap
from dylathleen.view.qt.package_list import ALL_PACKAGE_TYPES
from dylathleen.view.util import resource


BACKEND_GLYPHS = {
    'flatpak': 'boxes',
    'snap': 'origami',
    'AppImage': 'briefcase-business',
    'debget': 'package',
    'bin': 'square-terminal',
}


def package_type_icon(package_type: str, fallback_path: str, colors) -> QIcon:
    glyph = BACKEND_GLYPHS.get(package_type)
    return glyph_icon(glyph, colors['backends'][package_type]) if glyph else QIcon(fallback_path)


class PackageTypeDelegate(QStyledItemDelegate):
    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        if self.parent().property('compact'):
            option.text = ''
            option.features &= ~QStyleOptionViewItem.HasDisplay
            option.decorationPosition = QStyleOptionViewItem.Top
            option.decorationAlignment = Qt.AlignCenter


class PackageTypeList(QListWidget):
    def __init__(self, all_label: str, accessible_name: str):
        super().__init__()
        self.setObjectName('type_navigator')
        self.setAccessibleName(accessible_name)
        self.setCursor(Qt.PointingHandCursor)
        self.setIconSize(QSize(16, 16))
        self.setUniformItemSizes(True)
        self.setItemDelegate(PackageTypeDelegate(self))
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self._all_label = all_label
        self._available_types = None
        self.colors = LIGHT

    def _icon(self, key, path):
        icon = package_type_icon(key, path, self.colors)
        if key in BACKEND_GLYPHS:
            # Keep the backend identifiable even in the passive startup list.
            icon.addPixmap(glyph_pixmap(BACKEND_GLYPHS[key], self.colors['backends'][key], 16), QIcon.Disabled)
        return icon

    def theme_icons(self, colors):
        self.colors = colors
        for row in range(self.count()):
            item = self.item(row)
            key = item.data(Qt.UserRole)
            if key in BACKEND_GLYPHS:
                item.setIcon(self._icon(key, ''))

    def set_compact(self, compact: bool):
        # The compact navigator shares its column with the operation log.
        # Let the list scroll instead of forcing the entire window to grow.
        self.setMinimumHeight(32 if compact else 0)
        self.setProperty('compact', compact)
        self.style().unpolish(self)
        self.style().polish(self)
        self.doItemsLayout()
        self.updateGeometry()

    def sizeHint(self):
        return QSize(self.sizeHintForColumn(0), max(0, self.sizeHintForRow(0)) * self.count())

    def selectionCommand(self, index, event=None):
        # A filter always has one active item, including with modifier keys held.
        return QItemSelectionModel.ClearAndSelect if index.isValid() else QItemSelectionModel.NoUpdate

    def set_types(self, available_types: dict, selected: str):
        with QSignalBlocker(self):
            if available_types != self._available_types:
                self.clear()
                self._add_type(ALL_PACKAGE_TYPES, self._all_label, QIcon(resource.get_path('img/workspace/filter.svg')))
                # The navigation order follows the layout, independent of catalogue result order.
                order = dict.fromkeys(BACKEND_GLYPHS) | available_types
                for package_type, info in order.items():
                    if info is not None:
                        self._add_type(package_type, info['label'], self._icon(package_type, info['icon']))
                self._available_types = available_types
                self.updateGeometry()

            for row in range(self.count()):
                if self.item(row).data(Qt.UserRole) == selected:
                    self.setCurrentRow(row)
                    break

    def _add_type(self, package_type: str, label: str, icon: QIcon):
        item = QListWidgetItem(icon, label, self)
        item.setData(Qt.UserRole, package_type)
        item.setData(Qt.AccessibleTextRole, label)
        item.setToolTip(label)
