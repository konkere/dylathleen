import gc
from logging import getLogger
from unittest.mock import Mock, patch

from PyQt5.QtWidgets import QApplication

from dylathleen.api.abstract.controller import SettingsView
from dylathleen.context import generate_i18n, set_theme
from dylathleen.view.core.config import CoreConfigManager
from dylathleen.view.core.settings import GenericSettingsManager
from dylathleen.view.qt.qt_utils import no_cyclic_collection
from dylathleen.view.qt.settings import SettingsWindow
from dylathleen.view.util import resource
from tests.qt import QtTestCase, restore_style_sheet


class SettingsWindowTest(QtTestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication(['test', '-platform', 'offscreen'])

    def test_close_respects_a_protected_widget_walk(self):
        window = Mock(saving=False)
        with patch('dylathleen.view.qt.settings.save_preview_geometry'), no_cyclic_collection():
            with patch.object(gc, 'collect') as collect:
                SettingsWindow.closeEvent(window, Mock())
                collect.assert_not_called()

    def test_general_tab_fits_at_opening_with_russian_locale_and_theme(self):
        self.addCleanup(restore_style_sheet, self.qt, self.qt.styleSheet())
        set_theme('light', self.qt, getLogger(__name__))
        config = CoreConfigManager()
        config_data = config.get_default_config()
        config_data['locale'] = 'ru'
        i18n = generate_i18n(config_data, resource.get_path('locale'))
        downloader = Mock(list_available_multithreaded_clients=lambda: [])
        manager = GenericSettingsManager(Mock(i18n=i18n, file_downloader=downloader), [], [], config)
        with patch.object(config, 'get_config', return_value=config_data):
            settings = SettingsView(manager, manager.get_settings())
        window = SettingsWindow(Mock(get_settings=lambda: iter([settings])), i18n, Mock())
        self.addCleanup(window.close)
        window.adjustSize()
        window.show()
        self.qt.processEvents()
        self.assertEqual('Основные', window.tab_group.tabText(0))
        scroll = window.tab_group.currentWidget()
        self.assertEqual(0, scroll.horizontalScrollBar().maximum())
