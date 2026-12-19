"""Check placement under a disposable X11 window manager with three horizontal screens.

Run with QT_QPA_PLATFORM=xcb and PYTHONPATH pointing at the installed package.
For example, start Openbox inside Xephyr with +xinerama -extension RANDR
-origin 1280,0 -screen 1600x1000 -origin 0,0 -screen 1280x900
-origin 2880,0 -screen 1440x900. The check moves the pointer.
"""
import logging
import os
from argparse import Namespace
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PyQt5.QtCore import QPoint, QSize
from PyQt5.QtGui import QCursor
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication, QWidget

from dylathleen.manage import new_manage_panel
from dylathleen.view.core.config import CoreConfigManager
from pathlib import Path
from dylathleen.view.qt import qt_utils


def save_window(screen, maximized):
    stored = QWidget()
    stored.setObjectName('manage_window')
    stored.resize(920, 600)
    stored.move(screen.availableGeometry().topLeft() + QPoint(70, 90))
    stored.show()
    QTest.qWait(100)
    if maximized:
        stored.showMaximized()
        QTest.qWait(100)
    assert stored.windowHandle().screen() == screen and stored.isMaximized() == maximized
    qt_utils.save_window_geometry(stored)
    stored.close()


def check_launch(app, target, saved, maximized, next_screen):
    settings = qt_utils.window_settings()
    settings.clear()
    if saved is not None:
        save_window(saved, maximized)
    QCursor.setPos(target.availableGeometry().center())
    assert app.screenAt(QCursor.pos()) == target
    config = CoreConfigManager().get_default_config()
    config['download']['icons'] = False
    with (patch('dylathleen.manage.new_qt_application', return_value=app),
          patch('dylathleen.manage.gems.load_managers', return_value=[])):
        _, panel = new_manage_panel(Namespace(offline=True, settings=False, reset=False),
                                    config, logging.getLogger('launch'))
    window = panel.manage_window
    # The pointer may move during startup. The monitor at launch must still win.
    QCursor.setPos(next_screen.availableGeometry().center())

    def check_frame():
        frame = window.frameGeometry()
        assert window.windowHandle().screen() == target, (target.geometry(), frame)
        assert target.availableGeometry().contains(frame), (target.availableGeometry(), frame)

    try:
        with patch.object(window.thread_warnings, 'start'):
            window.show()
            QTest.qWait(150)
            window.load_without_packages()
            QTest.qWait(100)
            check_frame()
            assert window.isMaximized() == maximized
            if maximized:
                window.showNormal()
                QTest.qWait(150)
                check_frame()
            if saved is not None:
                assert window.size() == QSize(920, 600), window.size()
            # The launch screen must not prevent a later deliberate move.
            window.move(next_screen.availableGeometry().topLeft() + QPoint(50, 60))
            QTest.qWait(100)
            assert window.windowHandle().screen() == next_screen
            assert window._work_area == next_screen.availableGeometry()
            assert window._work_area.contains(window.frameGeometry())
    finally:
        window.close()


if __name__ == '__main__':
    if os.getenv('DYLATHLEEN_TEST_CONTAINER') != '1':
        raise SystemExit('Run in a disposable X11 test container.')
    application = QApplication([])
    screens = sorted(application.screens(), key=lambda screen: screen.geometry().left())
    assert application.platformName() == 'xcb' and len(screens) == 3
    with TemporaryDirectory() as home, patch('dylathleen.view.qt.qt_utils.get_profile') as profile:
        os.environ['XDG_CONFIG_HOME'] = home
        profile.return_value.config_dir = Path(home)
        for index, target in enumerate(screens):
            for saved in [None, *screens]:
                for maximized in ((False, True) if saved is not None else (False,)):
                    print('target', index, 'saved', screens.index(saved) if saved else 'fresh',
                          'maximized', maximized, flush=True)
                    check_launch(application, target, saved, maximized, screens[(index + 1) % 3])
        print('Three-screen launch checks passed.')
