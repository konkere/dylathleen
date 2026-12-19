import sys
from logging import Logger
from typing import Tuple

from PyQt5.QtCore import QObject, QLockFile, QStandardPaths
from PyQt5.QtWidgets import QApplication

from dylathleen.context import new_qt_application
from dylathleen.view.qt.systray import TrayIcon


def new_tray_icon(app_config: dict, logger: Logger) -> Tuple[QApplication, QObject]:
    app = new_qt_application(app_config=app_config, logger=logger, quit_on_last_closed=False)
    app.tray_lock = QLockFile(QStandardPaths.writableLocation(QStandardPaths.RuntimeLocation) + "/dylathleen-tray.lock")
    app.tray_lock.setStaleLockTime(0)
    if not app.tray_lock.tryLock():
        if app.tray_lock.error() == QLockFile.LockFailedError:
            sys.exit(0)
        sys.exit("Cannot lock the tray runtime directory.")
    tray_icon = TrayIcon(screen_size=app.primaryScreen().size(), config=app_config, logger=logger)

    return app, tray_icon
