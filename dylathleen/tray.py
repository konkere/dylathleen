import os
import sys
from logging import Logger
from typing import Tuple

from PyQt5.QtCore import QObject, QLockFile, QStandardPaths
from PyQt5.QtWidgets import QApplication

from dylathleen.session.ipc import Scope, Subscription
from dylathleen.session.service import legacy_running
from dylathleen.context import new_qt_application
from dylathleen.view.qt.systray import TrayIcon


def new_tray_icon(app_config: dict, logger: Logger, *, offline=False, automatic=False, subscribe=True) -> Tuple[QApplication, QObject]:
    app = new_qt_application(app_config=app_config, logger=logger, quit_on_last_closed=False)
    try:
        scope = Scope() if os.getenv('XDG_SESSION_TYPE', 'x11') == 'x11' else None
    except (ValueError, KeyError, OSError):
        scope = None
    if scope:
        app.tray_lock = scope.lock('tray')
        if not app.tray_lock or legacy_running(scope):
            sys.exit(0)
    else:
        app.tray_lock = QLockFile(QStandardPaths.writableLocation(QStandardPaths.RuntimeLocation) + "/dylathleen-tray.lock")
        app.tray_lock.setStaleLockTime(0)
        if not app.tray_lock.tryLock():
            sys.exit(0 if app.tray_lock.error() == QLockFile.LockFailedError else "Cannot lock the tray runtime directory.")
    tray_icon = TrayIcon(screen_size=app.primaryScreen().size(), config=app_config, logger=logger,
                         offline=offline)

    if subscribe and scope:
        app.subscription = Subscription(scope, tray_icon, offline, automatic)
        tray_icon.action_check.triggered.connect(app.subscription.check)
    return app, tray_icon
