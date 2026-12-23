import logging
import os
import shutil
from pathlib import Path
from subprocess import Popen
from threading import Thread

import yaml
from PyQt5.QtCore import QCoreApplication, QFileSystemWatcher, QSize, QSocketNotifier, pyqtSignal
from PyQt5.QtGui import QIcon
from PyQt5.QtWidgets import QApplication, QSystemTrayIcon, QMenu

from dylathleen import __app_name__, DISPLAY_NAME
from dylathleen.context import apply_font, generate_i18n, set_theme
from dylathleen.session.updates import message
from dylathleen.view.core.config import CoreConfigManager
from dylathleen.view.qt.about import AboutDialog
from dylathleen.view.util import util, resource


class TrayIcon(QSystemTrayIcon):
    child_finished = pyqtSignal()

    def __init__(self, config: dict, screen_size: QSize, logger: logging.Logger, manage_process: Popen = None,
                 settings_process: Popen = None, *, offline=False):
        super(TrayIcon, self).__init__()
        self.app_config = config
        self.launch_args = ['--offline'] if offline else []
        self.i18n = generate_i18n(config, resource.get_path('locale/tray'))
        self.screen_size = screen_size
        self.manage_process = manage_process
        self.settings_process = settings_process
        self.children = {}
        self.child_finished.connect(self._reap_windows)
        for process in (manage_process, settings_process):
            if process:
                self._watch(process)
        self.logger = logger

        self._load_icons(config['ui']['tray'])
        self.setIcon(self.icon_default)

        self.menu = QMenu()

        self.action_manage = self.menu.addAction(self.i18n['tray.action.manage'])
        self.action_manage.triggered.connect(self.show_manage_window)

        self.action_settings = self.menu.addAction(self.i18n['tray.settings'].capitalize())
        self.action_settings.triggered.connect(self.show_settings_window)

        self.action_check = self.menu.addAction(self.i18n['tray.action.check'])
        self.action_check.setEnabled(False)

        self.action_about = self.menu.addAction(self.i18n['tray.action.about'])
        self.action_about.triggered.connect(self.show_about)

        self.action_exit = self.menu.addAction(self.i18n['tray.action.exit'])
        self.action_exit.triggered.connect(lambda: QCoreApplication.exit())

        self.setContextMenu(self.menu)

        self.manage_window = None
        self.dialog_about = None
        self.settings_window = None

        self.report = {}
        self.activated.connect(self.handle_click)
        self.set_default_tooltip()
        self.config_manager = CoreConfigManager()
        path = Path(self.config_manager.file_path)
        # Watch the directory, since saving preferences replaces the YAML file atomically.
        path.parent.mkdir(parents=True, exist_ok=True)
        self.config_watcher = QFileSystemWatcher([str(path.parent)], self)
        self.config_watcher.directoryChanged.connect(self._settings_changed)

    def _load_icons(self, config):
        default = config['default_icon']
        updates = config['updates_icon']
        self.icon_default = QIcon(default) if default else QIcon.fromTheme('dylathleen_tray_default')
        self.icon_updates = QIcon(updates) if updates else QIcon.fromTheme('dylathleen_tray_updates')
        if self.icon_default.isNull():
            self.icon_default = util.get_default_icon(system=False)[1]
        if self.icon_updates.isNull():
            self.icon_updates = QIcon(resource.get_path('img/logo_update.svg'))

    def _settings_changed(self):
        try:
            config = self.config_manager.get_config()
        except (OSError, ValueError, yaml.YAMLError):
            self.logger.exception('Could not reload tray preferences')
            return
        ui, previous = config['ui'], self.app_config['ui']
        if ui['tray'] != previous['tray']:
            self._load_icons(ui['tray'])
            self.setIcon(self.icon_updates if self.report.get('available') else self.icon_default)
        fields = ('font_family', 'font_size', 'font_style')
        app = QApplication.instance()
        font_changed = any(ui[key] != previous[key] for key in fields)
        if font_changed:
            apply_font(app, *(ui[key] for key in fields))
        if font_changed or ui['theme'] != previous['theme']:
            set_theme(ui['theme'], app, self.logger)
        if config['locale'] != self.app_config['locale']:
            self.i18n = generate_i18n(config, resource.get_path('locale/tray'))
            for action, key in ((self.action_manage, 'tray.action.manage'), (self.action_settings, 'tray.settings'),
                                (self.action_check, 'tray.action.check'), (self.action_about, 'tray.action.about'),
                                (self.action_exit, 'tray.action.exit')):
                action.setText(self.i18n[key].capitalize() if key == 'tray.settings' else self.i18n[key])
            self.display_report(self.report)
        self.app_config = config

    def set_default_tooltip(self):
        self.setToolTip(f"{self.i18n['tray.action.manage']} ({DISPLAY_NAME})")

    def handle_click(self, reason):
        if reason == self.Trigger:
            self.show_manage_window()

    def display_report(self, state):
        self.report = state
        self.action_check.setEnabled(bool(state.get('checks')))
        self.setToolTip(message(state, self.i18n))
        icon = self.icon_updates if state.get('available') else self.icon_default
        if self.icon().cacheKey() != icon.cacheKey():
            self.setIcon(icon)

    def show_manage_window(self):
        self._reap_windows()
        if self.manage_process is None:
            self.manage_process = Popen([shutil.which(__app_name__) or __app_name__, *self.launch_args])
            self._watch(self.manage_process)

    def show_settings_window(self):
        self._reap_windows()
        if self.settings_process is None:
            self.settings_process = Popen([shutil.which(__app_name__) or __app_name__, '--settings', *self.launch_args])
            self._watch(self.settings_process)

    def _watch(self, process):
        try:
            fd = os.pidfd_open(process.pid)
        except (AttributeError, OSError):
            def wait():
                process.wait()
                self.child_finished.emit()
            Thread(target=wait, daemon=True).start()
        else:
            reader = QSocketNotifier(fd, QSocketNotifier.Read, self)
            reader.activated.connect(self._reap_windows)
            self.children[process] = reader

    def _reap_windows(self):
        for attr in ('settings_process', 'manage_process'):
            process = getattr(self, attr)
            if process is not None and process.poll() is not None:
                reader = self.children.pop(process, None)
                if reader:
                    reader.setEnabled(False)
                    os.close(int(reader.socket()))
                    reader.deleteLater()
                setattr(self, attr, None)

    def show_about(self):
        if self.dialog_about is None:
            self.dialog_about = AboutDialog(self.app_config)

        if self.dialog_about.isHidden():
            self.dialog_about.show()
