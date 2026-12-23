import faulthandler
import locale
import os
import sys
import traceback

import urllib3
from PyQt5.QtCore import QCoreApplication, Qt

from dylathleen import app_args
from dylathleen.commons.polkit import tty_agent
from dylathleen.view.core.config import CoreConfigManager
from dylathleen.view.core.profile import get_profile
from dylathleen.view.util import logs


def main(tray: bool = False):
    if not os.getenv('PYTHONUNBUFFERED'):
        os.environ['PYTHONUNBUFFERED'] = '1'

    if not os.getenv('XDG_RUNTIME_DIR'):
        os.environ['XDG_RUNTIME_DIR'] = f'/run/user/{os.getuid()}'

    faulthandler.enable()
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

    profile = get_profile()
    args = app_args.read()
    if profile.preview:
        if os.geteuid() == 0:
            sys.exit(f'Run {profile.command} as a regular user.')
        if args.reset:
            from dylathleen.view.util.util import clean_app_files
            clean_app_files([])
            return

    logger = logs.new_logger(profile.command, bool(args.logs))

    try:
        locale.setlocale(locale.LC_NUMERIC, '')
    except Exception:
        logger.error("Could not set locale 'LC_NUMBERIC' to '' to display localized numbers")
        traceback.print_exc()

    if args.offline:
        logger.warning("offline mode activated")

    from dylathleen.view.core.migration import migrate_preview
    migrate_preview(reset=args.reset)
    manager = CoreConfigManager()
    migrated = False
    warning = None
    if not (profile.preview or args.reset or tray or args.tray):
        from dylathleen.commons.harbor_move import prepare
        try:
            migrated = prepare(manager)
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
            logger.warning('Could not migrate personal icons', exc_info=True)
            warning = 'core.config.harbor.legacy'
    app_config = manager.get_config()

    if bool(app_config['ui']['auto_scale']):
        os.environ['QT_AUTO_SCREEN_SCALE_FACTOR'] = '1'
        logger.info("Auto screen scale factor activated")

    try:
        scale_factor = float(app_config['ui']['scale_factor'])
        os.environ['QT_SCALE_FACTOR'] = str(scale_factor)
        logger.info("Scale factor set to {}".format(scale_factor))
    except Exception:
        traceback.print_exc()

    if bool(app_config['ui']['hdpi']):
        logger.info("HDPI settings activated")
        QCoreApplication.setAttribute(Qt.AA_UseHighDpiPixmaps)
        QCoreApplication.setAttribute(Qt.AA_EnableHighDpiScaling)

    if tray or bool(args.tray):
        from dylathleen.tray import new_tray_icon
        app, widget = new_tray_icon(app_config, logger, offline=args.offline, automatic=args.session_tray)
    else:
        from dylathleen.manage import new_manage_panel
        app, widget = new_manage_panel(args, app_config, logger)
        if migrated and app_config['background']['icons']:
            from dylathleen.session.ipc import wake
            wake('--icons')
        if warning:
            from PyQt5.QtCore import QTimer
            from PyQt5.QtWidgets import QMessageBox
            QTimer.singleShot(0, lambda: QMessageBox.warning(widget, widget.windowTitle(), widget.i18n[warning]))

    try:
        tty_agent.start()
        widget.show()
        exit_code = app.exec_()
    finally:
        tty_agent.stop()
    from dylathleen.view.util.util import RESTART_EXIT_CODE, relaunch
    if exit_code == RESTART_EXIT_CODE:
        relaunch()
    sys.exit(exit_code)


def tray():
    main(tray=True)


if __name__ == '__main__':
    main()
