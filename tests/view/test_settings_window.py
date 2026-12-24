import gc
from logging import getLogger
from unittest import TestCase
from unittest.mock import Mock, patch

from PyQt5.QtCore import QRect, QSize
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication, QComboBox

from dylathleen.api.abstract.controller import SettingsView
from dylathleen.context import apply_style_sheet, generate_i18n, set_theme
from dylathleen.view.core.config import CoreConfigManager
from dylathleen.view.core.settings import GenericSettingsManager
from dylathleen.view.qt.qt_utils import no_cyclic_collection
from dylathleen.view.qt.settings import SettingsWindow
from dylathleen.view.util import resource


class SettingsWindowTest(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication(['test', '-platform', 'offscreen'])

    def test_close_respects_a_protected_widget_walk(self):
        window = Mock()
        with patch('dylathleen.view.qt.settings.save_window_geometry'), no_cyclic_collection():
            with patch.object(gc, 'collect') as collect:
                SettingsWindow.closeEvent(window, Mock())
                collect.assert_not_called()

    def test_general_tab_fits_at_opening_with_russian_locale_and_theme(self):
        self.addCleanup(apply_style_sheet, self.qt, self.qt.styleSheet())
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
        self.assertEqual('Общие', window.page.nav.item(0).text())
        scroll = window.page.stack.currentWidget()
        self.assertEqual(0, scroll.horizontalScrollBar().maximum())

    def test_session_preferences_fit_all_languages_and_themes(self):
        from dylathleen.stylesheet import WORKSPACE_PALETTES
        from dylathleen.view.qt.settings_form import FormLabel
        from dylathleen.view.util.translation import get_available_keys

        self.addCleanup(apply_style_sheet, self.qt, self.qt.styleSheet())
        for theme in WORKSPACE_PALETTES:
            set_theme(theme, self.qt, getLogger(__name__))
            for locale in sorted(get_available_keys()):
                with self.subTest(theme=theme, locale=locale), \
                        patch('dylathleen.view.qt.settings.restore_window_geometry', return_value=False), \
                        patch('dylathleen.view.qt.settings.save_window_geometry'), \
                        patch('dylathleen.view.core.settings.system_minutes', return_value=60):
                    window = SettingsWindow(*self.settings(locale))
                    try:
                        window.show()
                        for size in (QSize(690, 400), QSize(950, 680)):
                            window.resize(size)
                            for section in ('general', 'updates'):
                                window.page.nav.setCurrentRow(list(window.page.SECTIONS).index(section))
                                for _ in range(4):
                                    self.qt.processEvents()
                                page = window.page.stack.currentWidget()
                                self.assertEqual(0, page.horizontalScrollBar().maximum())
                                for label in page.findChildren(FormLabel):
                                    self.assertGreaterEqual(label.height(), label.heightForWidth(label.width()))
                                if section == 'updates':
                                    editor = page.findChild(QComboBox, 'session_updates')
                                    self.assertEqual('legacy', editor.currentData())
                                    for index in range(editor.count()):
                                        width = editor.fontMetrics().horizontalAdvance(editor.itemText(index))
                                        self.assertGreaterEqual(editor.width(), width + 24)
                    finally:
                        window.close()
                        window.deleteLater()

    def settings(self, locale='de'):
        config = CoreConfigManager()
        data = config.get_default_config()
        data['locale'] = locale
        i18n = generate_i18n(data, resource.get_path('locale'))
        downloader = Mock(list_available_multithreaded_clients=lambda: [])
        manager = GenericSettingsManager(Mock(i18n=i18n, file_downloader=downloader), [], [], config)
        with patch.object(config, 'get_config', return_value=data):
            settings = SettingsView(manager, manager.get_settings())
        return Mock(get_settings=lambda: iter([settings])), i18n

    def test_first_opening_fits_small_work_area_with_unreviewed_language(self):
        manager, i18n = self.settings()
        with patch('dylathleen.view.qt.settings.restore_window_geometry', return_value=False), \
                patch('dylathleen.view.qt.settings.dialog_work_area', return_value=QSize(690, 400)):
            window = SettingsWindow(manager, i18n)
        self.addCleanup(window.close)
        window.show()
        self.qt.processEvents()
        self.assertEqual(QSize(690, 400), window.size())
        chooser = window.findChild(QComboBox, 'locale')
        self.assertEqual('de', chooser.currentData())
        self.assertGreaterEqual(chooser.width(), chooser.fontMetrics().horizontalAdvance(chooser.currentText()))
        self.assertEqual(0, window.page.stack.currentWidget().horizontalScrollBar().maximum())

    def test_restored_settings_fit_after_a_work_area_change(self):
        area = self.qt.primaryScreen().availableGeometry()
        for saved in (QRect(area.x() + 40, area.bottom() - 150, 540, 400),
                      area.adjusted(-20, -20, 20, 20),
                      QRect(area.x() + 30, area.y() + 40, 540, 400)):
            with self.subTest(saved=saved), patch('dylathleen.view.qt.settings.save_window_geometry'):
                def restore(widget):
                    widget.setGeometry(saved)
                    return True

                with patch('dylathleen.view.qt.settings.restore_window_geometry', side_effect=restore):
                    window = SettingsWindow(*self.settings())
                try:
                    window.show()
                    self.assertTrue(QTest.qWaitForWindowExposed(window))
                    self.qt.processEvents()
                    self.assertTrue(area.contains(window.frameGeometry()), window.frameGeometry())
                    if area.contains(saved):
                        self.assertEqual(saved, window.geometry())
                finally:
                    window.close()

    def test_long_backend_labels_and_actions_fit_a_narrow_form_after_resizing(self):
        from PyQt5.QtGui import QFont
        from dylathleen.api.abstract.view import TextInputComponent
        from dylathleen.view.qt.settings_form import FormLabel, FormPage

        page = FormPage('Настройки', {})
        self.addCleanup(page.close)
        page.setFont(QFont('DejaVu Sans', 14))
        page.group('Индивидуальные настройки')
        page.add_component(TextInputComponent('Пользовательский каталог',
                                               tooltip='При смене каталога переносится содержимое. ' * 4))
        button = page.link('Обновить все приложения выбранного бэкенда', lambda: None)
        page.show()
        for width in (310, 680, 280):
            page.resize(width, 230)
            for _ in range(5):
                self.qt.processEvents()
            self.assertEqual(0, page.horizontalScrollBar().maximum())
            self.assertGreaterEqual(button.width(), button.sizeHint().width())
            for label in page.findChildren(FormLabel):
                self.assertGreaterEqual(label.height(), label.heightForWidth(label.width()), label.text())
