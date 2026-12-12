import gc
from io import StringIO
from typing import Optional

from PyQt5.QtCore import Qt, QCoreApplication, QThread, pyqtSignal
from PyQt5.QtGui import QCursor, QShowEvent
from PyQt5.QtWidgets import QWidget, QVBoxLayout, QSizePolicy, QPushButton, QHBoxLayout, QApplication

from dylathleen.api.abstract.controller import SoftwareManager
from dylathleen.api.abstract.view import MessageType
from dylathleen.view.core.controller import GenericSoftwareManager
from dylathleen.view.core.profile import get_profile
from dylathleen.view.qt import dialog
from dylathleen.view.qt.components import to_widget, new_spacer
from dylathleen.view.qt.dialog import ConfirmationDialog
from dylathleen.view.qt.qt_utils import centralize, dialog_work_area, restore_preview_geometry, save_preview_geometry
from dylathleen.view.qt.root import RootDialog
from dylathleen.view.qt.thread import AsyncAction
from dylathleen.view.util import util
from dylathleen.view.util.translation import I18n


class ReloadManagePanel(QThread):

    signal_finished = pyqtSignal()

    def __init__(self, manager: SoftwareManager):
        super(ReloadManagePanel, self).__init__()
        self.manager = manager

    def run(self):
        if isinstance(self.manager, GenericSoftwareManager):
            self.manager.reset_cache()

        self.manager.prepare(task_manager=None, root_password=None, internet_available=None)
        self.signal_finished.emit()


class SaveSettings(AsyncAction):
    def __init__(self, view, i18n):
        super().__init__(i18n)
        self.view = view
        self.result = None

    def run(self):
        self.result = self.view.save(self)


class SettingsWindow(QWidget):

    def __init__(self, manager: SoftwareManager, i18n: I18n, window: QWidget, parent: Optional[QWidget] = None):
        super(SettingsWindow, self).__init__(parent=parent, flags=Qt.CustomizeWindowHint | Qt.WindowTitleHint)
        self.setObjectName('settings_window')
        self.setWindowTitle(f"{i18n['settings'].capitalize()} ({get_profile().title})")
        self.setLayout(QVBoxLayout())
        self.manager = manager
        self.i18n = i18n
        self.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Preferred)
        self.window = window

        settings = next(iter(self.manager.get_settings()))
        self.thread_save_settings = SaveSettings(settings, i18n)
        self.thread_save_settings.finished.connect(self._settings_saved)
        self.thread_save_settings.signal_root_password.connect(self._ask_root_password)
        self.saving = False
        self._initial_width_pending = True
        self._geometry_restored = False

        self.tab_group = to_widget(settings.component, i18n)
        self.tab_group.setObjectName('settings')
        self.layout().addWidget(self.tab_group)

        lower_container = QWidget()
        lower_container.setObjectName('lower_container')
        lower_container.setProperty('container', 'true')
        lower_container.setLayout(QHBoxLayout())
        lower_container.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)

        self.bt_close = QPushButton()
        self.bt_close.setObjectName('cancel')
        self.bt_close.setAutoDefault(True)
        self.bt_close.setCursor(QCursor(Qt.PointingHandCursor))
        self.bt_close.setText(self.i18n['close'].capitalize())
        self.bt_close.clicked.connect(lambda: self.close())
        lower_container.layout().addWidget(self.bt_close)

        lower_container.layout().addWidget(new_spacer())

        self.bt_change = QPushButton()
        self.bt_change.setAutoDefault(True)
        self.bt_change.setObjectName('ok')
        self.bt_change.setCursor(QCursor(Qt.PointingHandCursor))
        self.bt_change.setText(self.i18n['change'].capitalize())
        self.bt_change.clicked.connect(self._save_settings)
        lower_container.layout().addWidget(self.bt_change)

        self.layout().addWidget(lower_container)

        self.thread_reload_panel = ReloadManagePanel(manager=manager)
        self.thread_reload_panel.signal_finished.connect(self._reload_manage_panel)
        centralize(self)

    def showEvent(self, event: Optional[QShowEvent]):
        super(SettingsWindow, self).showEvent(event)
        if self._initial_width_pending:
            self._initial_width_pending = False
            self._fit_initial_width()
            self._geometry_restored = restore_preview_geometry(self)
        if not self._geometry_restored:
            centralize(self)

    def _fit_initial_width(self):
        pages = [self.tab_group.widget(index) for index in range(self.tab_group.count())]
        for page in pages:
            page.widget().ensurePolished()
        # Qt caps the scroll area size hint before the window sees it.
        # Measure the actual forms and leave space for a vertical scrollbar.
        viewport_width = max(page.widget().sizeHint().expandedTo(page.widget().minimumSizeHint()).width()
                             + 2 * page.frameWidth() + page.verticalScrollBar().sizeHint().width()
                             for page in pages)
        scroll_hint = max(page.sizeHint().width() for page in pages)
        available = dialog_work_area(self).width()
        hint = self.sizeHint().width()
        self.setMinimumWidth(min(hint, available))
        width = min(max(self.width(), hint + max(0, viewport_width - scroll_hint)), available)
        self.resize(width, self.height())

    def closeEvent(self, event):
        if self.saving:
            event.ignore()
            return
        save_preview_geometry(self)
        if self.window and self.window.settings_window == self:
            self.deleteLater()
            self.window.settings_window = None
        elif not self.window:
            QCoreApplication.exit()

        # A close event can be delivered during a protected Qt widget walk.
        if gc.isenabled():
            gc.collect()

    def handle_display(self):
        if self.isMinimized():
            self.setWindowState(Qt.WindowNoState)
        elif self.isHidden():
            self.show()
        else:
            self.setWindowState(self.windowState() and Qt.WindowMinimized or Qt.WindowActive)

    def _save_settings(self):
        self.saving = True
        self.tab_group.setEnabled(False)
        self.bt_change.setEnabled(False)
        self.bt_close.setEnabled(False)

        self.thread_save_settings.start()

    def _ask_root_password(self):
        self.thread_save_settings.set_root_password(*RootDialog.ask_password(self.manager.context, self.i18n))

    def _settings_saved(self):
        self.saving = False
        success, warnings = self.thread_save_settings.result

        if success:
            if not self.window:
                ConfirmationDialog(title=self.i18n['success'].capitalize(),
                                   body=f"<p>{self.i18n['settings.changed.success.warning']}</p>",
                                   i18n=self.i18n,
                                   confirmation_label=self.i18n['ok'],
                                   confirmation_icon=False,
                                   deny_button=False).ask()
                QCoreApplication.exit()
            elif ConfirmationDialog(title=self.i18n['warning'].capitalize(),
                                    body=f"<p>{self.i18n['settings.changed.success.warning']}</p>"
                                         f"<p>{self.i18n['settings.changed.success.reboot']}</p>",
                                    i18n=self.i18n).ask():
                self.close()
                util.restart_app()
            else:
                self.thread_reload_panel.start()
                QApplication.setOverrideCursor(Qt.WaitCursor)
        else:
            msg = StringIO()
            msg.write(f"<p>{self.i18n['settings.error']}</p>")

            for w in warnings or ():
                msg.write(f'<p style="font-weight: bold">* {w}</p><br/>')

            dialog.show_message(title=self.i18n['warning'].capitalize(), body=msg.getvalue(), type_=MessageType.WARNING)

            self.tab_group.setEnabled(True)
            self.bt_change.setEnabled(True)
            self.bt_close.setEnabled(True)

    def _reload_manage_panel(self):
        if self.window and self.window.isVisible():
            self.window.reload()

        QApplication.restoreOverrideCursor()
        self.close()
