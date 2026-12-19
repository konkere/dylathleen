from PyQt5.QtCore import QPoint, QRect, Qt
from PyQt5.QtTest import QTest

from dylathleen.context import apply_style_sheet, set_theme
from dylathleen.stylesheet import WORKSPACE_PALETTES
from dylathleen.view.qt.workspace_style import apply_workspace_style
from tests.view.package_window import PackageWindowTest


class ViewMenuTest(PackageWindowTest):
    def assert_mark(self, window, expected):
        self.assertEqual([expected], [key for key, action in window.view_actions.items() if action.isChecked()])
        self.assertEqual([expected], [key for key, action in window.view_actions.items() if action.text().endswith('\t✓')])
        self.assertEqual(window.view_button.icon().cacheKey(), window.view_actions[expected].icon().cacheKey())

    def test_menu_selection_follows_switching_theme_and_restart(self):
        self.addCleanup(self.qt.setPalette, self.qt.palette())
        self.addCleanup(apply_style_sheet, self.qt, self.qt.styleSheet())
        window = self.window
        window._on_work_area_changed(QRect(0, 0, 1600, 900))
        window.resize(1280, 620)
        menu = window.view_button.menu()
        self.addCleanup(menu.close)
        current = 'normal'
        for theme in WORKSPACE_PALETTES:
            set_theme(theme, self.qt, window.logger)
            apply_workspace_style(window, theme)
            for expected in ('full', 'compact', 'normal'):
                with self.subTest(theme=theme, mode=expected):
                    self.qt.processEvents()
                    menu.popup(window.view_button.mapToGlobal(QPoint(0, window.view_button.height())))
                    self.qt.processEvents()
                    self.assert_mark(window, current)
                    self.assertTrue(menu.isVisible())
                    menu.setActiveAction(window.view_actions[expected])
                    QTest.keyClick(menu, Qt.Key_Return)
                    self.assert_mark(window, expected)
                    self.assertFalse(menu.isVisible())
                    current = expected

                    # A fresh window reads the mode from the same isolated windows.ini.
                    restarted = type(window)(window.i18n, window.icon_cache, window.manager, window.config,
                                             window.context, window.http_client, window.logger, window.icon_app)
                    self.assert_mark(restarted, expected)
                    restarted.deleteLater()
