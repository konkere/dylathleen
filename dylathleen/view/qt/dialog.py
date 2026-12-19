from typing import List, Optional

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QIcon, QCursor
from PyQt5.QtWidgets import QMessageBox, QLabel, QWidget, QHBoxLayout, QDialog, QVBoxLayout, QSizePolicy, QPushButton, \
    QBoxLayout, QCheckBox, QPlainTextEdit, QStyle, QStyleOptionButton, QStylePainter

from dylathleen.api.abstract.view import MessageType
from dylathleen.view.qt.components import FormQt, new_spacer
from dylathleen.view.qt import qt_utils
from dylathleen.view.util.translation import I18n

MSG_TYPE_MAP = {
    MessageType.ERROR: QMessageBox.Critical,
    MessageType.INFO: QMessageBox.Information,
    MessageType.WARNING: QMessageBox.Warning
}


def show_message(title: str, body: str, type_: MessageType, icon: Optional[QIcon] = None):
    popup = QMessageBox()
    popup.setWindowTitle(title)
    popup.setText(body)
    popup.setIcon(MSG_TYPE_MAP[type_])
    popup.setProperty('messageTone', type_.name.lower())

    if icon:
        popup.setWindowIcon(icon)

    popup.exec_()


class DialogButton(QPushButton):
    """Centre a single-line caption by its visible glyphs, keeping the native button style."""
    def paintEvent(self, event):
        option = QStyleOptionButton()
        self.initStyleOption(option)
        if not option.text or not option.icon.isNull() or '\n' in option.text or '&' in option.text:
            return super().paintEvent(event)

        painter = QStylePainter(self)
        label, option.text = option.text, ''
        painter.drawControl(QStyle.CE_PushButton, option)
        option.text = label
        option.rect = self.style().subElementRect(QStyle.SE_PushButtonContents, option, self)
        metrics = option.fontMetrics
        ink = metrics.tightBoundingRect(label)
        # Qt centres the line box, whose baseline depends on the full font ascent.
        baseline = option.rect.y() + (option.rect.height() - metrics.height()) // 2 + metrics.ascent()
        target = (self.height() - ink.height()) / 2 - ink.y()
        painter.translate(0, target - baseline)
        painter.drawControl(QStyle.CE_PushButtonLabel, option)


def add_dialog_buttons(layout, *, cancel=None, confirm=None, alternative=None):
    """Place an optional separate action before the cancel and confirm pair."""
    for button in (alternative, cancel, confirm):
        if button is not None:
            layout.addWidget(button)


class ConfirmationDialog(QDialog):

    def __init__(self, title: str, body: Optional[str], i18n: I18n, icon: Optional[QIcon] = None,
                 widgets: Optional[List[QWidget]] = None, confirmation_button: bool = True, deny_button: bool = True,
                 window_cancel: bool = False, confirmation_label: Optional[str] = None, deny_label: Optional[str] = None,
                 confirmation_icon: bool = True, min_width: Optional[int] = None,
                 min_height: Optional[int] = None, max_width: Optional[int] = None,
                 confirmation_icon_type: MessageType = MessageType.INFO, count_selected: bool = False,
                 scroll_content: bool = True, reverse_button_order: bool = False):
        super(ConfirmationDialog, self).__init__()

        if not window_cancel:
            self.setWindowFlags(Qt.CustomizeWindowHint | Qt.WindowTitleHint)

        self.setLayout(QVBoxLayout())
        self.setWindowTitle(title)
        self.setProperty('labelTone', confirmation_icon_type.name.lower())
        self.setSizePolicy(QSizePolicy.MinimumExpanding, QSizePolicy.Preferred)
        self.setMinimumWidth(min_width if min_width and min_width > 0 else 250)

        if max_width is not None and max_width > 0:
            self.setMaximumWidth(max_width)

        if isinstance(min_height, int) and min_height > 0:
            self.setMinimumHeight(min_height)

        self.confirmed = False

        if icon:
            self.setWindowIcon(icon)

        container_body = QWidget()
        container_body.setObjectName('confirm_container_body')
        container_body.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)

        container_body.setLayout(QVBoxLayout() if widgets else QHBoxLayout())
        if not widgets:
            if confirmation_icon:
                lb_icon = QLabel()
                lb_icon.setObjectName("confirm_dialog_icon")
                lb_icon.setProperty("type", confirmation_icon_type.name.lower())
                container_body.layout().addWidget(lb_icon)

        if body:
            lb_msg = QLabel(body)
            lb_msg.setObjectName('confirm_msg')
            lb_msg.setWordWrap(True)
            container_body.layout().addWidget(lb_msg)

        if widgets:
            for w in widgets:
                container_body.layout().addWidget(w)

        # A text editor owns its scrolling. Plain forms without an editor
        # can still need a viewport on a small screen.
        if scroll_content or not container_body.findChild(QPlainTextEdit):
            scroll = qt_utils.dialog_body(self, container_body)
        else:
            scroll = None
            self.layout().addWidget(container_body, 1)

        container_bottom = QWidget()
        container_bottom.setObjectName('confirm_container_bottom')
        container_bottom.setSizePolicy(QSizePolicy.MinimumExpanding, QSizePolicy.Preferred)
        container_bottom.setLayout(QHBoxLayout())
        self.layout().addWidget(container_bottom)

        container_bottom.layout().addWidget(new_spacer())

        bt_confirm = bt_cancel = None
        if confirmation_button:
            bt_confirm = DialogButton(confirmation_label.capitalize() if confirmation_label else i18n['popup.button.yes'])
            bt_confirm.setObjectName('ok')
            bt_confirm.setCursor(QCursor(Qt.PointingHandCursor))
            bt_confirm.setDefault(True)
            bt_confirm.setAutoDefault(True)
            if count_selected:
                boxes = container_body.findChildren(QCheckBox)
                label = bt_confirm.text()

                def update_count():
                    count = sum(box.isChecked() for box in boxes)
                    bt_confirm.setText(f'{label} ({count})')
                    bt_confirm.setEnabled(count > 0)

                for box in boxes:
                    box.toggled.connect(update_count)
                update_count()

            bt_confirm.clicked.connect(self.confirm)

        if deny_button:
            bt_cancel = DialogButton(deny_label.capitalize() if deny_label else i18n['popup.button.no'])
            bt_cancel.setObjectName('bt_cancel')
            bt_cancel.setCursor(QCursor(Qt.PointingHandCursor))
            bt_cancel.clicked.connect(self.close)

            if not confirmation_button:
                bt_cancel.setDefault(True)
                bt_cancel.setAutoDefault(True)

        # A binary choice can return True for the negative answer (e.g. Flatpak scope).
        left, right = (bt_confirm, bt_cancel) if reverse_button_order else (bt_cancel, bt_confirm)
        add_dialog_buttons(container_bottom.layout(), cancel=left, confirm=right)

        container_bottom.ensurePolished()
        margins = self.layout().contentsMargins()
        width = min(qt_utils.dialog_work_area(self).width(), self.maximumWidth())
        if container_bottom.sizeHint().width() + margins.left() + margins.right() > width:
            container_bottom.layout().setDirection(QBoxLayout.TopToBottom)
        qt_utils.fit_dialog(self, scroll)
        if scroll and widgets and len(widgets) == 1 and isinstance(widgets[0], FormQt):
            self.layout().setGeometry(self.rect())
            width = scroll.width() - scroll.verticalScrollBar().sizeHint().width()
            if (container_body.minimumSizeHint().width() > width or
                    container_body.heightForWidth(width) >= scroll.height() or
                    self.height() >= qt_utils.dialog_work_area(self).height()):
                widgets[0].fit_short_form()
                qt_utils.fit_dialog(self, scroll)

    def confirm(self):
        self.confirmed = True
        self.close()

    def ask(self) -> bool:
        self.exec_()
        return self.confirmed


def ask_confirmation(title: str, body: str, i18n: I18n, icon: Optional[QIcon] = None,
                     widgets: List[QWidget] = None) -> bool:
    popup = ConfirmationDialog(title=title, body=body, i18n=i18n, icon=icon, widgets=widgets)
    popup.exec_()
    return popup.confirmed
