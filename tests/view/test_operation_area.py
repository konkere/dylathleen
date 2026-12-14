from unittest.mock import patch

from PyQt5.QtCore import QPoint
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QPushButton

from dylathleen.gems.appimage.model import AppImage
from dylathleen.gems.flatpak.model import FlatpakApplication
from tests.view.package_window import PackageWindowTest


class OperationAreaTest(PackageWindowTest):
    def test_refresh_preserves_commands_and_restores_availability_even_on_failure(self):
        w = self.window
        self.full_view()
        packages = [AppImage(name='Local', installed=True, install_id='local', i18n=w.i18n),
                    FlatpakApplication(id='org.app', name='App', installed=True, update=True, version='1')]
        self.refresh_installed(packages)
        refresh = w.findChild(QPushButton, 'bt_refresh')
        controls = (*w._navigator_buttons, w.type_navigator, w.search_bar, w.input_name,
                    w.check_updates, w.check_apps, refresh, w.bt_upgrade)

        def positions():
            return [(c.isVisible(), c.mapTo(w, QPoint()), c.size()) for c in controls]

        for mode in ('full', 'normal', 'compact'):
            w.view_actions[mode].trigger()
            for result in (packages, None):
                with self.subTest(mode=mode, failure=result is None), patch.object(w.thread_refresh, 'start') as start:
                    QTest.qWait(20)
                    before = positions()
                    enabled = [c.isEnabled() for c in controls]
                    self.assertTrue(all(c.isVisible() for c in controls))
                    refresh.click()
                    start.assert_called_once()
                    QTest.qWait(20)
                    self.assertEqual(before, positions())
                    self.assertTrue(w.view_button.isEnabled())
                    self.assertFalse(any(c.isEnabled() for c in controls))
                    refresh.click()
                    start.assert_called_once()
                    w._finish_refresh_packages({'installed': result, 'types': None})
                    QTest.qWait(20)
                    self.assertEqual(before, positions())
                    self.assertEqual(enabled, [c.isEnabled() for c in controls])
                    self.assertEqual(2, len(w.pkgs_installed))
