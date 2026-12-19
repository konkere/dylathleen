"""Transient pages share the workspace slot while the package view stays alive."""
from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QWidget


class WorkspacePage(QWidget):
    def __init__(self, window):
        super().__init__(window)
        self.host = window
        self.setFocusPolicy(Qt.StrongFocus)

    def can_leave(self, after_save=None):
        return True

    def back(self):
        self.host.leave_page()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.back()
        else:
            super().keyPressEvent(event)
