import json
import logging
import os
import shutil
import shlex
import sys
import traceback
from io import StringIO
from subprocess import Popen
from threading import Lock, Thread
from typing import List, Optional, Tuple

from PyQt5.QtCore import QThread, pyqtSignal, QCoreApplication, QSize
from PyQt5.QtGui import QIcon
from PyQt5.QtWidgets import QSystemTrayIcon, QMenu

from dylathleen import __app_name__, DISPLAY_NAME
from dylathleen.api.abstract.model import PackageUpdate
from dylathleen.api.http import HttpClient
from dylathleen.commons import system
from dylathleen.context import generate_i18n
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
    exitcode, output = system.execute(f'{shlex.quote(cli_path)} updates -f json --with-status')
    if exitcode != 0:
        logger.warning('Command "%s updates" returned exit code %s', CLI_NAME, exitcode)
        return None
    try:
        result = json.loads(output)
        updates = [PackageUpdate(pkg_id=u['id'], name=u['name'], version=u['version'], pkg_type=u['type'])
                   for u in result['updates']]
        return updates, bool(result['incomplete']), bool(result.get('review_required'))
    except (ValueError, KeyError, TypeError):
        logger.warning('Command "%s updates" returned invalid JSON', CLI_NAME)
        return None


class UpdateCheck(QThread):

    signal = pyqtSignal(list, bool, bool)

    def __init__(self, check_interval: int, lock: Lock, check_file: bool, logger: logging.Logger, parent=None):
        super(UpdateCheck, self).__init__(parent)
        self.check_interval = check_interval
        self.lock = lock
        self.check_file = check_file
        self.logger = logger

    def _notify_updates(self):
        with self.lock:
            result = list_updates(self.logger)
            if result is not None:
                self.signal.emit(*result)

        self.sleep(int(self.check_interval * 60))

    def run(self):
        while True:
            if self.check_file:
                if os.path.exists(TRAY_CHECK_FILE):
                    self._notify_updates()
                    try:
                        os.remove(TRAY_CHECK_FILE)
                    except Exception:
                        traceback.print_exc()
                else:
                    self.sleep(self.check_interval)
            else:
                self._notify_updates()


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
        self.logger = logger
        self.http_client = HttpClient(logger=logger)

        if config['ui']['tray']['default_icon']:
            self.icon_default = QIcon(config['ui']['tray']['default_icon'])
        else:
            self.icon_default = QIcon.fromTheme('dylathleen_tray_default')

        if self.icon_default.isNull():
            self.icon_default = util.get_default_icon(system=False)[1]

        if config['ui']['tray']['updates_icon']:
            self.icon_updates = QIcon(config['ui']['tray']['updates_icon'])
        else:
            self.icon_updates = QIcon.fromTheme('dylathleen_tray_updates')

        if self.icon_updates.isNull():
            self.icon_updates = QIcon(resource.get_path('img/logo_update.svg'))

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
        self.check_incomplete = False
        self.check_review_required = False

        self.check_lock = Lock()
        self.check_thread = UpdateCheck(check_interval=int(config['updates']['check_interval']), check_file=False, lock=self.check_lock, logger=logger)
        self.check_thread.signal.connect(self.notify_updates)
        self.check_thread.start()

        self.recheck_thread = UpdateCheck(check_interval=5, check_file=True, lock=self.check_lock, logger=logger)
        self.recheck_thread.signal.connect(self.notify_updates)
        self.recheck_thread.start()

        self.update_thread = AppUpdateCheck(http_client=self.http_client, logger=self.logger, i18n=self.i18n)
        self.update_thread.start()

        self.activated.connect(self.handle_click)
        self.set_default_tooltip()

    def set_default_tooltip(self):
        self.setToolTip(f"{self.i18n['tray.action.manage']} ({DISPLAY_NAME})")

    def handle_click(self, reason):
        if reason == self.Trigger:
            self.show_manage_window()

    def verify_updates(self, notify_user: bool = True):
        Thread(target=self._verify_updates, args=(notify_user,), daemon=True).start()

    def _verify_updates(self, notify_user: bool):
        result = list_updates(self.logger)
        if result is not None:
            self.notify_updates(*result, notify_user=notify_user)

    def notify_updates(self, updates: List[PackageUpdate], check_incomplete: bool = False,
                       review_required: bool = False, notify_user: bool = True):
        with self.lock_notify:
            update_keys = {f'{up.type}:{up.id}:{up.version}' for up in updates}
            changed = bool(update_keys.difference(self.last_updates))
            became_incomplete = check_incomplete and not self.check_incomplete
            became_review_required = review_required and not self.check_review_required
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
                    for kind, count in sorted(ups_by_type.items()):
                        msg.write(f'\n  * {kind} ({count})')
                message = msg.getvalue()
            else:
                message = f"{self.i18n['tray.action.manage']} ({DISPLAY_NAME})"

            if review_required:
                message += '\n' + self.i18n['tray.warning.appimage_review']
            elif check_incomplete:
                message += '\n' + self.i18n['tray.warning.incomplete_appimage']
            self.setToolTip(message)
            new_icon = self.icon_updates if self.last_updates else self.icon_default
            if self.icon().cacheKey() != new_icon.cacheKey():
                self.setIcon(new_icon)
            if self.update_notification and notify_user and (changed or became_incomplete or became_review_required):
                util.notify_user(msg=message)

    def show_manage_window(self):
        if self.manage_process is None:
            self.manage_process = Popen([shutil.which(__app_name__) or __app_name__])
        elif self.manage_process.poll() is not None:  # it means it has finished
            self.manage_process = None
            self.show_manage_window()

    def show_settings_window(self):
        if self.settings_process is None:
            self.settings_process = Popen([shutil.which(__app_name__) or __app_name__, '--settings'])
        elif self.settings_process.poll() is not None:  # it means it has finished
            self.settings_process = None
            self.show_settings_window()

    def show_about(self):
        if self.dialog_about is None:
            self.dialog_about = AboutDialog(self.app_config)

        if self.dialog_about.isHidden():
            self.dialog_about.show()
