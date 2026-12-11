from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QStyledItemDelegate, QStyleOptionViewItem, QToolButton

from dylathleen.view.qt.package_table_model import PackageColumn, can_mark_update


def limit_cell_text(text, metrics, width):
    text_width = metrics.horizontalAdvance(text)
    if text_width > width:
        # Preserve the table's screen-relative limits for long names and descriptions.
        length = max(0, int(len(text) * width / text_width) - 3)
        return text[:length] + '...'
    return text


class UpgradeToggleButton(QToolButton):
    def __init__(self, pkg, i18n, set_checked):
        super().__init__()
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setCheckable(True)
        self.setAccessibleName(f"{i18n['updates'].capitalize()} — {pkg.name}")
        if can_mark_update(pkg):
            self.clicked.connect(lambda unchecked: set_checked(not unchecked))
            self.setToolTip('{} {}'.format(i18n['manage_window.apps_table.upgrade_toggle.tooltip'],
                                           i18n['manage_window.apps_table.upgrade_toggle.enabled.tooltip']))
        else:
            self.setEnabled(False)
            self.setProperty('enabled', 'false')
            self.setToolTip(i18n[f'{pkg.model.gem_name}.update.disabled.tooltip'] or
                            '{} {}'.format(i18n['manage_window.apps_table.upgrade_toggle.tooltip'],
                                           i18n['manage_window.apps_table.upgrade_toggle.disabled.tooltip']))
        self.set_update_checked(pkg.update_checked)

    def set_update_checked(self, checked):
        self.setChecked(not checked)
        if self.isEnabled():
            self.setProperty('toggled', str(checked).lower())
        self.style().unpolish(self)
        self.style().polish(self)


class PackageTableDelegate(QStyledItemDelegate):
    """Paint text cells and host the existing Qt controls in rich cells."""

    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        if self.parent().uses_cell_widget(index):
            option.text = ''
            option.features &= ~(QStyleOptionViewItem.HasDisplay | QStyleOptionViewItem.HasCheckIndicator)
        elif option.text:
            limit = 0.15 if index.column() == PackageColumn.NAME else 0.18
            width = self.parent().screen_width * limit
            option.text = limit_cell_text(option.text, option.fontMetrics, width)

    def createEditor(self, parent, option, index):
        editor = self.parent().create_cell_widget(index)
        if editor is not None:
            editor.setParent(parent)
        return editor

    def setEditorData(self, editor, index):
        if index.column() == PackageColumn.UPDATES:
            button = editor.findChild(UpgradeToggleButton)
            if button is not None:
                button.set_update_checked(index.data(Qt.CheckStateRole) == Qt.Checked)

    def updateEditorGeometry(self, editor, option, index):
        editor.setGeometry(option.rect)

    def editorEvent(self, event, model, option, index):
        # The update control owns check activation, including when focused by Tab.
        return False
