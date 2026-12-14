from collections import defaultdict

from PyQt5.QtWidgets import QVBoxLayout, QPushButton, QStackedWidget

from dylathleen.commons.html import description_text
from dylathleen.view.core.settings import backend_key, backend_icon, backend_name
from dylathleen.view.qt.inspector import WrappedLabel
from dylathleen.view.qt.pages import WorkspacePage
from dylathleen.view.qt.settings_form import FormPage


class BackendActionsPage(WorkspacePage):
    """Only expose operations yielded by the existing controller for the current inventory."""
    def __init__(self, window):
        super().__init__(window)
        self.setObjectName('backend_actions')
        self.i18n = window.i18n
        self.stack = QStackedWidget()
        layout = QVBoxLayout(self)
        layout.addWidget(self.stack)
        self.index = FormPage(self.i18n['manage_window.backend_actions_menu'], self.i18n)
        self.stack.addWidget(self.index)
        common, groups = [], defaultdict(list)
        for action in window.custom_actions:
            if action.manager is None or action.manager is window.manager:
                common.append(action)
            else:
                groups[backend_key(action.manager)].append(action)
        self.links = {}
        if common:
            self._group(self.i18n['actions.common'], common)
        if groups:
            self.index.group(self.i18n['actions.individual'])
            for label, key in sorted(((backend_name(k, self.i18n), k) for k in groups), key=lambda x: x[0].casefold()):
                self._group(label, groups[key], backend_icon(key))
        back = QPushButton('‹  ' + self.i18n['actions.applications'])
        back.clicked.connect(window.leave_page)
        layout.addWidget(back)
        self.setFocusProxy(next(iter(self.links.values()), back))

    def _group(self, label, actions, icon=None):
        page = FormPage(label, self.i18n)
        self.stack.addWidget(page)
        back = page.link('‹  ' + self.i18n['back'], self.back)

        def open_group():
            self.stack.setCurrentWidget(page)
            back.setFocus()

        self.links[page] = self.index.link(label, open_group, icon)
        for action in actions:
            button = page.link(self.i18n[action.i18n_label_key],
                               lambda _, selected=action: self.host.begin_execute_custom_action(None, selected),
                               action.icon_path)
            if action.i18n_description_key:
                tip = self.i18n[action.i18n_description_key]
                button.setToolTip(tip)
                page.rows.addWidget(WrappedLabel(description_text(tip), 'hint'))

    def back(self):
        current = self.stack.currentWidget()
        if current is self.index:
            super().back()
        else:
            self.stack.setCurrentWidget(self.index)
            self.links[current].setFocus()
