import gc
import logging
import os
from html import escape

from PyQt5.QtCore import QEvent, Qt, QThread, QSignalBlocker, QSize
from PyQt5.QtGui import QFontDatabase, QKeySequence
from PyQt5.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QApplication, QListWidget, QStackedWidget, \
    QLineEdit, QListWidgetItem, QShortcut, QDialog, QLabel, QSpinBox, QComboBox

from dylathleen.api.abstract.controller import SoftwareManager
from dylathleen.api.abstract.view import MessageType, FormComponent
from dylathleen.commons.html import description_text
from dylathleen.commons.update_schedule import valid_minutes
from dylathleen.context import apply_font, set_theme
from dylathleen.stylesheet import WORKSPACE_PALETTES
from dylathleen.view.core.controller import GenericSoftwareManager
from dylathleen.view.core.profile import get_profile
from dylathleen.view.qt import dialog
from dylathleen.view.qt.dialog import ConfirmationDialog, DialogButton, add_dialog_buttons
from dylathleen.view.qt.font_picker import FontPicker
from dylathleen.view.qt.inspector import InventorySummary
from dylathleen.view.qt.inventory_snapshot import load_inventory
from dylathleen.view.qt.pages import WorkspacePage
from dylathleen.view.qt.qt_utils import (
    centralize, dialog_work_area, no_cyclic_collection, restore_window_geometry, save_window_geometry,
)
from dylathleen.view.qt.root import RootDialog
from dylathleen.view.qt.settings_form import FontSize, FormLabel, FormPage, combo, number
from dylathleen.view.qt.thread import AsyncAction
from dylathleen.view.qt.workspace_style import apply_workspace_style
from dylathleen.view.util import util


class ReloadManagePanel(QThread):

    def __init__(self, manager: SoftwareManager):
        super(ReloadManagePanel, self).__init__()
        self.manager = manager

    def run(self):
        if isinstance(self.manager, GenericSoftwareManager):
            self.manager.reset_cache()

        self.manager.prepare(task_manager=None, root_password=None, internet_available=None)


class SaveSettings(AsyncAction):
    def __init__(self, view, i18n):
        super().__init__(i18n)
        self.view = view
        self.result = None

    def run(self):
        try:
            self.result = self.view.save(self)
        except Exception as error:
            logging.exception('Saving preferences failed')
            self.result = False, [escape(str(error))]


class LeaveSettingsDialog(QDialog):
    DISCARD = 2

    def __init__(self, parent, i18n):
        super().__init__(parent)
        self.setWindowTitle(i18n['prefs.exit'])
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(i18n['prefs.unsaved']))
        buttons = QHBoxLayout()
        layout.addLayout(buttons)
        actions = {}
        for key, result in (('discard', self.DISCARD), ('stay', self.Rejected), ('save', self.Accepted)):
            button = DialogButton(i18n['prefs.' + key])
            button.setAutoDefault(False)
            if key == 'stay':
                button.setDefault(True)
                button.setFocus()
            elif key == 'save':
                button.setObjectName('ok')
            button.clicked.connect(lambda checked, choice=result: self.done(choice))
            actions[key] = button
        add_dialog_buttons(buttons, alternative=actions['discard'], cancel=actions['stay'], confirm=actions['save'])


class SettingsPage(WorkspacePage):
    STARTUP_FIELDS = {'locale': (), 'hdpi': ('ui',), 'auto_scale': ('ui',), 'scale_factor': ('ui',)}
    SECTIONS = {
        'general': ('locale', 'boot.load_apps', 'sys_notify', 'session_tray', 'session_icons', 'harbor'),
        'appearance': ('hdpi', 'auto_scale', 'scalef', 'table_max', 'down_icons', 'def_icon', 'up_icon'),
        'updates': ('updates_interval', 'session_updates'),
        'download': ('down_mthread', 'mthread_client', 'download.check_ssl'),
        'backends': (),
        'advanced': ('store_pwd', 'dep_check', 'trim_after_upgrade', 'data_exp', 'icon_exp'),
    }

    def __init__(self, window):
        super().__init__(window)
        self.setObjectName('preferences')
        self.i18n = window.i18n
        self.manager = window.manager
        self.standalone = isinstance(window, SettingsWindow)
        self.saving = False
        self.accepted = False
        self.after_save = None
        view = next(iter(self.manager.get_settings()))
        tabs = view.component
        self.appearance = tabs.get_tab('core.ui').get_content().appearance
        self.original = self.appearance.copy()
        self.applied_appearance = self.original.copy()
        self.saved_config = self.manager.configman.get_config()
        self.thread_save_settings = SaveSettings(view, self.i18n)
        self.thread_save_settings.finished.connect(self._settings_saved)
        self.thread_save_settings.signal_root_password.connect(self._ask_root_password)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        content = QHBoxLayout()
        layout.addLayout(content, 1)
        self.sidebar = QVBoxLayout()
        content.addLayout(self.sidebar)
        self.search = QLineEdit()
        self.search.setObjectName('settings_search')
        self.search.setPlaceholderText(self.i18n['prefs.search'])
        self.search.setAccessibleName(self.i18n['prefs.search'])
        self.search.setClearButtonEnabled(True)
        self.sidebar.addWidget(self.search)
        self.nav = QListWidget()
        self.nav.setObjectName('preferences_nav')
        self.sidebar.addWidget(self.nav)
        self.stack = QStackedWidget()
        content.addWidget(self.stack, 1)
        self.forms = {}
        core = {c.id: c for tab in tabs.tabs if tab.id and tab.id.startswith('core.')
                for form in tab.get_content().components if isinstance(form, FormComponent) for c in form.components}
        self.interval = core['updates_interval']
        for key, fields in self.SECTIONS.items():
            label = self.i18n['prefs.' + key]
            self.nav.addItem(label)
            page = self.new_form(key, label)
            if key == 'appearance':
                self._appearance_fields(page)
                page.group(self.i18n['prefs.display'])
            for name in fields:
                if name in core:
                    if name == 'data_exp':
                        page.group(self.i18n['prefs.cache'])
                    if name == 'def_icon':
                        page.group(self.i18n['core.config.tab.tray'])
                    page.add_component(core[name])
        self._backend_forms(tabs)
        self.results = QListWidget()
        self.results.setObjectName('settings_results')
        self.results.setWordWrap(True)
        self.results.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.results.setAccessibleName(self.i18n['prefs.search'])
        self.stack.addWidget(self.results)
        self.search.textChanged.connect(self._search)
        self.search.returnPressed.connect(lambda: self._jump(self.results.currentItem()))
        self.results.itemClicked.connect(self._jump)
        self.results.itemActivated.connect(self._jump)
        QShortcut(QKeySequence.Find, self, self.search.setFocus, context=Qt.WidgetWithChildrenShortcut)
        self.nav.currentRowChanged.connect(self._section)
        self.nav.itemClicked.connect(lambda item: self._section(self.nav.row(item)))
        self.nav.setCurrentRow(0)
        self._fit_sidebar()
        self.setFocusProxy(self.nav)

        buttons = QHBoxLayout()
        layout.addLayout(buttons)
        buttons.addStretch()
        cancel = DialogButton(self.i18n['cancel'].capitalize())
        cancel.setObjectName('cancel')
        cancel.clicked.connect(self.cancel)
        save = DialogButton(self.i18n['prefs.save'])
        save.setObjectName('ok')
        save.clicked.connect(self.save)
        add_dialog_buttons(buttons, cancel=cancel, confirm=save)

    def new_form(self, key, title):
        form = FormPage(title, self.i18n, compact=key == 'general')
        form.setAccessibleName(title)
        self.forms[key] = form
        self.stack.addWidget(form)
        return form

    def _section(self, index):
        self.search.clear()
        self.stack.setCurrentIndex(index)

    def _search(self, text):
        words = text.casefold().split()
        if not words:
            if self.stack.currentWidget() is self.results:
                self.stack.setCurrentWidget(self.before_search)
            return
        if self.stack.currentWidget() is not self.results:
            self.before_search = self.stack.currentWidget()
        self.results.clear()
        self.targets = []
        for key, page in self.forms.items():
            path = page.accessibleName()
            if key.startswith('backend.'):
                path = self.i18n['prefs.backends'] + ' › ' + path
            for label, tip, editor in page.fields:
                description = description_text(tip) if tip else ''
                searchable = f'{path} {label} {description}'.casefold()
                if all(word in searchable for word in words):
                    item = QListWidgetItem(f'{label}\n{path}', self.results)
                    item.setToolTip(description or path)
                    self.targets.append((key, page, editor))
        if self.targets:
            self.results.setCurrentRow(0)
        else:
            QListWidgetItem(self.i18n['prefs.not_found'], self.results).setFlags(Qt.NoItemFlags)
        self.stack.setCurrentWidget(self.results)

    def _jump(self, item):
        if not self.search.text().strip() or not item or not self.targets:
            return
        key, page, editor = self.targets[self.results.row(item)]
        self.search.clear()
        self.nav.setCurrentRow(list(self.SECTIONS).index(key if key in self.SECTIONS else 'backends'))
        self.stack.setCurrentWidget(page)
        editor.setFocus()
        page.ensureWidgetVisible(editor.parentWidget(), 0, 8)

    def _backend_forms(self, tabs):
        index = self.forms['backends']
        selector = tabs.get_tab('core.types')
        if not selector:
            index.rows.addWidget(FormLabel(self.i18n['prefs.none']))
            return
        gems = selector.get_content().components[1].get_component('gems')
        common = self._backend_page('backend.common', self.i18n['prefs.common'])
        common.rows.addWidget(FormLabel(self.i18n['prefs.enable'], 'hint'))
        for option in gems.options:
            common.toggle_option(gems, option)
        index.group(self.i18n['prefs.individual'])
        for option in gems.options:
            views = [tab for tab in tabs.tabs if (tab.id or '').startswith(f'backend.{option.value}.')]
            if views:
                page = self._backend_page('backend.' + option.value, option.label, views[0].icon_path)
                for tab in views:
                    if len(views) > 1:
                        page.group(tab.label)
                    page.add_component(tab.get_content())
            else:
                button = index.link(option.label, lambda: None, option.icon_path)
                button.setEnabled(False)
                reason = option.tooltip if option.read_only else self.i18n['prefs.none']
                index.rows.addWidget(FormLabel(reason or self.i18n['prefs.unavailable'], 'hint'))
                index.install_guide(option)

    def _backend_page(self, key, label, icon=None):
        form = self.new_form(key, label)
        form.link('‹  ' + self.i18n['back'], self.back)
        self.forms['backends'].link(label, lambda: self.stack.setCurrentWidget(form), icon)
        return form

    def back(self):
        if self.search.text():
            self.search.clear()
        elif self.stack.currentIndex() >= len(self.SECTIONS):
            self.stack.setCurrentWidget(self.forms['backends'])
            self.nav.setFocus()
        else:
            super().back()

    def _fit_sidebar(self):
        self.nav.setFixedWidth(max(self.nav.fontMetrics().horizontalAdvance(self.nav.item(i).text())
                                   for i in range(self.nav.count())) + 36)

        self.search.setFixedWidth(self.nav.width())

    def _appearance_fields(self, page):
        prefs = self.appearance
        system = self.i18n['prefs.system']
        theme = combo([(self.i18n['theme.' + k], k, None) for k in WORKSPACE_PALETTES], prefs['theme'])
        family = FontPicker(system, prefs['font_family'], self.i18n['prefs.font_search'])
        style = QComboBox()
        fonts = QFontDatabase()

        def styles(current):
            app = QApplication.instance()
            system_font = app.property('system_font') or app.font()
            with QSignalBlocker(style):
                style.clear()
                style.addItem(system, None)
                for name in fonts.styles(family.currentData() or system_font.family()):
                    style.addItem(name, name)
                style.setCurrentIndex(max(0, style.findData(current)))

        styles(prefs['font_style'])
        size = number(prefs['font_size'] or 0, ' ' + self.i18n['prefs.pt'], high=512, spin_type=FontSize)
        size.setSpecialValueText(system)
        for key, box in (('theme', theme), ('family', family), ('font_style', style)):
            page.field(key, self.i18n['prefs.' + key], None, box, box.currentData)
        page.field('size', self.i18n['prefs.size'], None, size, size.value)

        def preview(key, value):
            prefs[key] = value
            self._apply(prefs)

        theme.currentIndexChanged.connect(lambda: preview('theme', theme.currentData()))
        def change_family():
            prefs['font_family'] = family.currentData()
            styles(prefs['font_style'])
            preview('font_style', style.currentData())

        family.currentIndexChanged.connect(change_family)
        style.currentIndexChanged.connect(lambda: preview('font_style', style.currentData()))
        size.valueChanged.connect(lambda value: preview('font_size', value or None))

    def _apply(self, prefs):
        app = QApplication.instance()
        font_changed = any(prefs[key] != self.applied_appearance[key]
                           for key in ('font_family', 'font_size', 'font_style'))
        with no_cyclic_collection():
            if font_changed:
                apply_font(app, prefs['font_family'], prefs['font_size'], prefs['font_style'])
            set_theme(prefs['theme'], app, logging.getLogger(__name__))
            if not self.standalone:
                apply_workspace_style(self.host, prefs['theme'])
                if font_changed:
                    self.host.fit_workspace_font()
        self.applied_appearance = prefs.copy()
        self._fit_sidebar()

    def cancel(self):
        if not self.saving:
            self.accepted = True
            self.host.leave_page()

    def can_leave(self, after_save=None):
        if self.saving:
            return False
        focus = QApplication.focusWidget()
        if isinstance(focus, QSpinBox) and self.isAncestorOf(focus) and not self.accepted:
            focus.interpretText()
        if not self.accepted and any(page.changed() for page in self.forms.values()):
            dialog = LeaveSettingsDialog(self, self.i18n)
            choice = dialog.exec_()
            dialog.deleteLater()
            if choice == dialog.Accepted:
                self.save(after_save=after_save)
            if choice != dialog.DISCARD:
                return False
        if self.appearance != self.original:
            self._apply(self.original)
        return True

    def save(self, *, after_save=None):
        if self.saving:
            return
        try:
            minutes = self.interval.get_int_value()
        except ValueError:
            minutes = None
        if not self.interval.read_only and not valid_minutes(minutes):
            self.search.clear()
            self.nav.setCurrentRow(list(self.SECTIONS).index('updates'))
            self._error([self.i18n['core.config.updates.interval.invalid']])
            return
        self.after_save = after_save
        self.saving = True
        self.setEnabled(False)
        self.thread_save_settings.start()

    def _ask_root_password(self):
        self.thread_save_settings.set_root_password(*RootDialog.ask_password(self.manager.context, self.i18n))

    def _error(self, warnings):
        body = ''.join(f'<p>{line}</p>' for line in (self.i18n['settings.error'], *(warnings or ())))
        dialog.show_message(title=self.i18n['warning'].capitalize(), body=body, type_=MessageType.WARNING)

    def _settings_saved(self):
        success, messages = self.thread_save_settings.result
        if not success:
            self.after_save = None
            self.saving = False
            self.setEnabled(True)
            self._error(messages)
            return
        if messages:
            dialog.show_message(title=self.i18n['settings'].capitalize(),
                                body=''.join(f'<p>{line}</p>' for line in messages), type_=MessageType.INFO)
        self.accepted = True
        self.original = self.appearance.copy()
        config = self.manager.configman.get_config()
        if any(self.saved_config.get(key) != config.get(key) for key in ('background', 'updates', 'harbor')):
            from dylathleen.session.ipc import wake
            wake('--reload')
        restart = self.restart_fields(self.saved_config, config)
        backends_changed = any(page.changed() for key, page in self.forms.items() if key.startswith('backend.'))
        self.manager.apply_config(config)
        if 'backend.common' in self.forms and self.forms['backend.common'].changed():
            # Drop disabled entries even when the owner restarts instead of reloading.
            summary = InventorySummary() if self.standalone else self.host.inspector.summary
            summary.configure(self.manager)
            load_inventory(summary.enabled, prune=True)
        if self.standalone:
            if restart:
                ConfirmationDialog(self.i18n['success'], self._restart_message(restart, offer_restart=False), self.i18n,
                                   confirmation_label=self.i18n['close'].capitalize(), deny_button=False).ask()
            self.saving = False
            self.host.close()
            return
        host = self.host
        host.config.update(config)
        host.table_apps.set_download_icons(bool(config['download']['icons']),
                                           refresh=self.saved_config.get('harbor') != config.get('harbor'))
        host.icon_cache.set_expiration(int(config['memory_cache']['icon_expiration']))
        if restart and ConfirmationDialog(self.i18n['settings'], self._restart_message(restart), self.i18n).ask():
            self.saving = False
            host.leave_page()
            if 'auto_scale' in restart and not config['ui']['auto_scale']:
                os.environ.pop('QT_AUTO_SCREEN_SCALE_FACTOR', None)
            util.restart_app()
            return
        if backends_changed:
            self.reload_thread = ReloadManagePanel(self.manager)
            self.reload_thread.finished.connect(self._finish)
            self.reload_thread.start()
        else:
            self._finish()

    @classmethod
    def restart_fields(cls, before, after):
        return tuple(key for key, path in cls.STARTUP_FIELDS.items()
                     if (before[path[0]] if path else before)[key] != (after[path[0]] if path else after)[key])

    def _restart_message(self, fields, *, offer_restart=True):
        reasons = []
        if 'locale' in fields:
            reasons.append(self.i18n['prefs.restart.locale'])
        if any(field != 'locale' for field in fields):
            reasons.append(self.i18n['prefs.restart.scale'])
        heading = 'prefs.restart' if offer_restart else 'prefs.restart.notice'
        return '<br>'.join((self.i18n[heading], *reasons))

    def _finish(self):
        self.saving = False
        host = self.host
        host.leave_page()
        limit = host.config['ui']['table']['max_displayed'] or 0
        if limit != host.display_limit:
            host.display_limit = limit
            host._follow_active_package()
            host._render_page()
        if hasattr(self, 'reload_thread'):
            host.reload(self.after_save)
        elif self.after_save:
            self.after_save()


class SettingsWindow(QWidget):
    """The tray and --settings entry point use the same editors without a package window."""
    def __init__(self, manager, i18n, window=None):
        super().__init__()
        self.setObjectName('settings_window')
        self.setWindowTitle(f"{i18n['settings'].capitalize()} ({get_profile().title})")
        self.manager = manager
        self.i18n = i18n
        self.page = SettingsPage(self)
        QVBoxLayout(self).addWidget(self.page)
        if not restore_window_geometry(self):
            self.resize(QSize(820, 620).boundedTo(dialog_work_area(self)))
            centralize(self)

    def showEvent(self, event):
        super().showEvent(event)
        # On X11 the window manager supplies the frame margins only after mapping.
        if not event.spontaneous() and self.windowHandle() is not None:
            self.windowHandle().installEventFilter(self)

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Expose and watched is self.windowHandle() and watched.isExposed():
            watched.removeEventFilter(self)
            area = watched.screen().availableGeometry()
            frame = self.frameGeometry()
            if not (self.isMaximized() or self.isFullScreen() or self.isMinimized() or area.contains(frame)):
                margins = frame.size() - self.size()
                self.resize(self.size().boundedTo(area.size() - margins))
                frame = self.frameGeometry()
                self.move(max(area.left(), min(frame.left(), area.right() - frame.width() + 1)),
                          max(area.top(), min(frame.top(), area.bottom() - frame.height() + 1)))
        return super().eventFilter(watched, event)

    def leave_page(self):
        self.close()

    def closeEvent(self, event):
        if not self.page.can_leave():
            event.ignore()
            return
        save_window_geometry(self)
        if gc.isenabled():
            gc.collect()
