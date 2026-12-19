from PyQt5.QtCore import QEvent, QModelIndex, QObject, QPersistentModelIndex, QSize, Qt
from PyQt5.QtGui import QFontMetrics, QPainter, QPalette
from PyQt5.QtWidgets import QStyle, QLabel, QStyledItemDelegate, QStyleOptionViewItem, QToolButton

from dylathleen.view.qt.workspace_icons import glyph_pixmap
from dylathleen.view.qt.package_table_model import PackageColumn, can_mark_update
from dylathleen.view.qt.qt_utils import emphasize_font


class ElidedLabel(QLabel):
    """Keep the original cell text and elide each line at its allocated width."""

    def minimumSizeHint(self):
        return QSize(0, super().minimumSizeHint().height())

    def displayed_text(self):
        metrics = self.fontMetrics()
        width = self.contentsRect().width()
        return '\n'.join(metrics.elidedText(line, Qt.ElideRight, width) for line in self.text().split('\n'))

    def paintEvent(self, event):
        text = self.displayed_text()
        if text == self.text():
            super().paintEvent(event)
            return

        painter = QPainter(self)
        painter.setFont(self.font())
        self.style().drawItemText(painter, self.contentsRect(), self.alignment(), self.palette(),
                                  self.isEnabled(), text, self.foregroundRole())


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


class CellButtonFocus(QObject):
    """Tab moves between child buttons without moving the view's current index."""

    def __init__(self, editor, table, index):
        super().__init__(editor)
        self.table = table
        self.index = QPersistentModelIndex(index)

    def eventFilter(self, button, event):
        if (event.type() == QEvent.FocusIn and event.reason() in (Qt.TabFocusReason, Qt.BacktabFocusReason)
                and self.index.isValid()):
            self.table.scrollTo(QModelIndex(self.index))
        return False


class PackageTableDelegate(QStyledItemDelegate):
    """Paint text cells and host the existing Qt controls in rich cells."""

    def paint(self, painter, option, index):
        # Keep the row fill continuous across persistent editors and painted cells.
        cell = QStyleOptionViewItem(option)
        focused = cell.state & QStyle.State_HasFocus
        cell.state &= ~QStyle.State_HasFocus
        super().paint(painter, cell, index)
        if index.column() == PackageColumn.INSTALLED:
            installed = index.data(Qt.UserRole)
            colors = self.parent().colors
            pixmap = glyph_pixmap('circle-check' if installed else 'circle',
                                  colors['current' if installed else 'muted'], 16)
            painter.drawPixmap(option.rect.center().x() - 7, option.rect.center().y() - 7, pixmap)
        if focused:
            line = option.rect.adjusted(2, option.rect.height() - 3, -2, -1)
            painter.fillRect(line, option.palette.link())

    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        if self.parent().uses_cell_widget(index):
            option.text = ''
            option.features &= ~(QStyleOptionViewItem.HasDisplay | QStyleOptionViewItem.HasCheckIndicator)
        elif index.column() == PackageColumn.DESCRIPTION:
            option.features &= ~QStyleOptionViewItem.WrapText
            color = self.parent().description_color
            if color is not None:
                option.palette.setColor(QPalette.Text, color)
                option.palette.setColor(QPalette.HighlightedText, color)
        elif index.column() == PackageColumn.NAME:
            option.features &= ~QStyleOptionViewItem.WrapText
            emphasize_font(option.font)
            option.fontMetrics = QFontMetrics(option.font)

    def createEditor(self, parent, option, index):
        editor = self.parent().create_cell_widget(index)
        if editor is not None:
            editor.setParent(parent)
            buttons = editor.findChildren(QToolButton)
            if buttons:
                focus = CellButtonFocus(editor, self.parent(), index)
                for button in buttons:
                    button.installEventFilter(focus)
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
