import json
import logging
import os
import shutil
import sys
import time
from io import StringIO
from pathlib import Path
from subprocess import Popen, SubprocessError, run
from threading import Lock
from typing import List, Optional, Tuple

import yaml
from PyQt5.QtCore import QThread, pyqtSignal, QCoreApplication, QFileSystemWatcher, QSize, QTimer
from PyQt5.QtGui import QIcon
from PyQt5.QtWidgets import QApplication, QSystemTrayIcon, QMenu

from dylathleen import __app_name__, DISPLAY_NAME
from dylathleen.api.abstract.model import PackageUpdate
from dylathleen.api.http import HttpClient
from dylathleen.commons.update_schedule import current_minutes
from dylathleen.context import apply_font, generate_i18n, set_theme
from dylathleen.view.core.config import CoreConfigManager
from dylathleen.view.core.tray_client import TRAY_CHECK_FILE
from dylathleen.view.core.update import check_for_update
from dylathleen.view.qt.about import AboutDialog
from dylathleen.view.util import util, resource
from dylathleen.view.util.translation import I18n

CLI_NAME = f'{__app_name__}-cli'


def get_cli_path() -> str:
    sibling = os.path.join(os.path.dirname(os.path.abspath(sys.argv[0])), CLI_NAME)
    return sibling if os.access(sibling, os.X_OK) else shutil.which(CLI_NAME)


def list_updates(logger: logging.Logger) -> Optional[Tuple[List[PackageUpdate], bool, bool]]:
    cli_path = get_cli_path()
    if not cli_path:
        logger.warning('"%s" seems not to be installed', CLI_NAME)
        return None
    process = run([cli_path, 'updates', '-f', 'json', '--with-status', '--system-snapshot'], capture_output=True)
    if process.returncode:
        logger.warning('Command "%s updates" returned exit code %s', CLI_NAME, process.returncode)
        return None
    try:
        result = json.loads(process.stdout)
        incomplete = result['incomplete']
        review = result.get('review_required', False)
        if not (isinstance(result['updates'], list) and isinstance(incomplete, bool) and isinstance(review, bool)):
            raise ValueError
        updates = []
        for item in result['updates']:
            if not isinstance(item['type'], str) or not item['type']:
                raise ValueError
            updates.append(PackageUpdate(pkg_id=item['id'], name=item['name'], version=item['version'],
                                         pkg_type=item['type'], revision=item.get('revision')))
        return updates, incomplete, review
    except (ValueError, KeyError, TypeError):
        logger.warning('Command "%s updates" returned an invalid report', CLI_NAME)
        return None


class UpdateCheck(QThread):

    signal = pyqtSignal(list, bool, bool)
    failed = pyqtSignal()

    def __init__(self, logger: logging.Logger, parent=None):
        super().__init__(parent)
        self.logger = logger

    def run(self):
        last_check = None
        while not self.isInterruptionRequested():
            try:
                minutes = current_minutes()
                try:
                    os.remove(TRAY_CHECK_FILE)
                    requested = True
                except FileNotFoundError:
                    requested = False
                if requested or (minutes and (last_check is None or time.monotonic() - last_check >= minutes * 60)):
                    result = list_updates(self.logger)
                    last_check = time.monotonic()
                    if result is None:
                        self.failed.emit()
                    else:
                        self.signal.emit(*result)
            except (OSError, ValueError, SubprocessError):
                self.logger.warning('Could not run the scheduled update check', exc_info=True)
                self.failed.emit()
            self.sleep(5)


class AppUpdateCheck(QThread):

    def __init__(self, http_client: HttpClient, logger: logging.Logger, i18n: I18n, interval: int = 300):
        super(AppUpdateCheck, self).__init__()
        self.interval = interval
        self.http_client = http_client
        self.logger = logger
        self.i18n = i18n

    def run(self):
        while True:
            update_msg = check_for_update(http_client=self.http_client, logger=self.logger, i18n=self.i18n, tray=True)

            if update_msg:
                util.notify_user(msg=update_msg)

            self.sleep(self.interval)


class TrayIcon(QSystemTrayIcon):

    def __init__(self, config: dict, screen_size: QSize, logger: logging.Logger, manage_process: Popen = None, settings_process: Popen = None):
        super(TrayIcon, self).__init__()
        self.app_config = config
        self.i18n = generate_i18n(config, resource.get_path('locale/tray'))
        self.screen_size = screen_size
        self.manage_process = manage_process
        self.settings_process = settings_process
        self.child_timer = QTimer(self)
        self.child_timer.timeout.connect(self._reap_windows)
        self.child_timer.start(500)
        self.logger = logger
        self.http_client = HttpClient(logger=logger)

        self._load_icons(config['ui']['tray'])
        self.setIcon(self.icon_default)

        self.menu = QMenu()

        self.action_manage = self.menu.addAction(self.i18n['tray.action.manage'])
        self.action_manage.triggered.connect(self.show_manage_window)

        self.action_settings = self.menu.addAction(self.i18n['tray.settings'].capitalize())
        self.action_settings.triggered.connect(self.show_settings_window)

        self.action_about = self.menu.addAction(self.i18n['tray.action.about'])
        self.action_about.triggered.connect(self.show_about)

        self.action_exit = self.menu.addAction(self.i18n['tray.action.exit'])
        self.action_exit.triggered.connect(lambda: QCoreApplication.exit())

        self.setContextMenu(self.menu)

        self.manage_window = None
        self.dialog_about = None
        self.settings_window = None

        self.last_updates = set()
        self.update_notification = bool(config['system']['notifications'])
        self.lock_notify = Lock()
        self.check_failed = False
        self.check_incomplete = False
        self.check_review_required = False

        self.check_thread = UpdateCheck(logger=logger)
        self.check_thread.signal.connect(self.notify_updates)
        self.check_thread.failed.connect(self.notify_failure)
        self.check_thread.start()

        self.update_thread = AppUpdateCheck(http_client=self.http_client, logger=self.logger, i18n=self.i18n)
        self.update_thread.start()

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
        self.update_notification = bool(config['system']['notifications'])
        if ui['tray'] != previous['tray']:
            self._load_icons(ui['tray'])
            self.setIcon(self.icon_updates if self.last_updates else self.icon_default)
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
                                (self.action_about, 'tray.action.about'), (self.action_exit, 'tray.action.exit')):
                action.setText(self.i18n[key].capitalize() if key == 'tray.settings' else self.i18n[key])
            self.update_thread.i18n = self.i18n
            self.set_default_tooltip()
        self.app_config = config

    def set_default_tooltip(self):
        self.setToolTip(f"{self.i18n['tray.action.manage']} ({DISPLAY_NAME})")

    def handle_click(self, reason):
        if reason == self.Trigger:
            self.show_manage_window()

    def notify_failure(self):
        # No usable report. Keep the last known updates and icon until a valid check arrives.
        with self.lock_notify:
            message = f"{self.i18n['tray.action.manage']} ({DISPLAY_NAME})\n{self.i18n['tray.warning.failed']}"
            self.setToolTip(message)
            if self.update_notification and not self.check_failed:
                util.notify_user(msg=message)
            self.check_failed = True

    def notify_updates(self, updates: List[PackageUpdate], check_incomplete: bool = False,
                       review_required: bool = False, notify_user: bool = True):
        with self.lock_notify:
            update_keys = {f'{up.type}:{up.id}:{up.version}' + (f':{up.name}:{up.revision}' if up.revision else '')
                           for up in updates}
            changed = bool(update_keys.difference(self.last_updates))
            became_incomplete = check_incomplete and not self.check_incomplete
            became_review_required = review_required and not self.check_review_required
            self.check_failed = False
            self.check_incomplete = check_incomplete
            self.check_review_required = review_required
            if updates or not check_incomplete:
                self.last_updates = update_keys

            if updates:
                ups_by_type = {}
                for update in updates:
                    ups_by_type[update.type] = ups_by_type.get(update.type, 0) + 1

                msg = StringIO()
                msg.write(self.i18n[f"notification.update{'' if len(updates) == 1 else 's'}"].format(len(updates)))
                if len(ups_by_type) > 1:
                    for kind, count in sorted(ups_by_type.items(), key=lambda item: item[0].casefold()):
                        msg.write(f'\n  * {kind} ({count})')
                message = msg.getvalue()
            else:
                message = f"{self.i18n['tray.action.manage']} ({DISPLAY_NAME})"

            if check_incomplete:
                message += '\n' + self.i18n['tray.warning.incomplete']
            if review_required:
                message += '\n' + self.i18n['tray.warning.appimage_review']
            self.setToolTip(message)
            new_icon = self.icon_updates if self.last_updates else self.icon_default
            if self.icon().cacheKey() != new_icon.cacheKey():
                self.setIcon(new_icon)
            if self.update_notification and notify_user and (changed or became_incomplete or became_review_required):
                util.notify_user(msg=message)

    def show_manage_window(self):
        self._reap_windows()
        if self.manage_process is None:
            self.manage_process = Popen([shutil.which(__app_name__) or __app_name__])

    def show_settings_window(self):
        self._reap_windows()
        if self.settings_process is None:
            self.settings_process = Popen([shutil.which(__app_name__) or __app_name__, '--settings'])

    def _reap_windows(self):
        if self.manage_process is not None and self.manage_process.poll() is not None:
            self.manage_process = None
        if self.settings_process is not None and self.settings_process.poll() is not None:
            self.settings_process = None

    def show_about(self):
        if self.dialog_about is None:
            self.dialog_about = AboutDialog(self.app_config)

        if self.dialog_about.isHidden():
            self.dialog_about.show()
