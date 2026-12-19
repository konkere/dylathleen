import logging
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch

from PyQt5.QtCore import Qt, QSize
from PyQt5.QtWidgets import QApplication, QLabel, QScrollArea, QToolButton, QWidget

from dylathleen.gems.appimage import ROOT_DIR
from dylathleen.gems.appimage.controller import AppImageManager
from dylathleen.gems.appimage.model import AppImage
from dylathleen.view.qt.apps_table import PackagesTable
from dylathleen.view.qt.package_table_model import PackageColumn
from dylathleen.view.qt.components import to_widget
from dylathleen.view.qt.dialog import ConfirmationDialog
from dylathleen.view.qt.info import InfoDialog
from dylathleen.view.qt.view_model import PackageView
from dylathleen.view.util.translation import I18n, get_available_keys, get_locale_keys


class AppImageCatalogueViewTest(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication(['test', '-platform', 'offscreen'])

    def setUp(self):
        gem_locale = str(Path(ROOT_DIR) / 'resources/locale')
        ru = {**get_locale_keys('ru')[1], **get_locale_keys('ru', gem_locale)[1]}
        self.i18n = I18n('ru', ru, 'en', {})
        self.parent = QWidget()
        self.addCleanup(self.parent.close)
        self.parent.i18n = self.i18n
        self.parent.begin_execute_custom_action = Mock()
        self.manager = AppImageManager(Mock(i18n=self.i18n))
        self.table = PackagesTable(self.parent, None, False, logging.getLogger(__name__))

    def test_source_install_form_fits_at_opening(self):
        gem_locale = str(Path(ROOT_DIR) / 'resources/locale')
        wide = QSize(1100, 780)
        cases = [(language, wide) for language in sorted(get_available_keys())]
        cases.append(('de', QSize(696, 402)))
        for language, area in cases:
            with self.subTest(language=language, area=area):
                locale = {**get_locale_keys(language)[1], **get_locale_keys(language, gem_locale)[1]}
                i18n = I18n(language, locale, 'en', {})
                manager = AppImageManager(Mock(i18n=i18n))
                watcher = Mock()
                watcher.request_confirmation.return_value = False
                self.assertIsNone(manager._source_form(watcher, with_name=True, default_name='QOwnNotes'))
                request = watcher.request_confirmation.call_args.kwargs
                widgets = [to_widget(form, i18n) for form in request['components']]
                with patch('dylathleen.view.qt.qt_utils.dialog_work_area', return_value=area):
                    dialog = ConfirmationDialog(request['title'], request['body'], i18n,
                                                widgets=widgets, min_width=request['min_width'])
                try:
                    dialog.show()
                    self.qt.processEvents()
                    scroll = dialog.findChild(QScrollArea)
                    self.assertEqual(dialog.size(), dialog.size().boundedTo(area))
                    if area == wide:
                        self.assertEqual(0, scroll.verticalScrollBar().maximum())
                    self.assertEqual(0, scroll.horizontalScrollBar().maximum())
                finally:
                    dialog.close()

    def test_unavailable_rows_have_compact_status_wrap_details_and_offer_explicit_source(self):
        rows = (('QOwnNotes', 'catalogue_unsupported', 'https://example.org/obs'),
                ('Plexamp', 'catalogue_no_link', None))
        for name, reason, page in rows:
            with self.subTest(name=name):
                pkg = AppImage(name=name, source_page=page, i18n=self.i18n,
                               description='<p>Notes &amp; tasks</p><p>Second paragraph</p>'
                                           '<script>ignored</script><img src="https://example.org/image">')
                pkg.source_problem = reason
                view = PackageView(pkg, self.i18n)
                self.table.update_packages([view])
                table_model = self.table.model()
                cell = self.table.indexWidget(table_model.index(0, PackageColumn.VERSION))
                self.assertEqual(cell.findChild(QLabel, 'app_version').text(), 'Недоступно')
                explanation = self.i18n[f'appimage.source.{reason}']
                self.assertIn(explanation, cell.toolTip())

                editor = self.table.indexWidget(table_model.index(0, PackageColumn.INSTALLATION))
                source = editor.findChild(QToolButton, 'bt_install_source')
                self.assertEqual(source.text(), 'Из источника…')
                source.click()
                target, action = self.parent.begin_execute_custom_action.call_args.args
                self.assertIs(target, view)
                self.assertEqual(action.manager_method, 'install_source')

                data = self.manager.get_info(pkg)
                self.assertEqual(data['description'], 'Notes & tasks\nSecond paragraph')
                self.assertEqual(data['installation_status'], explanation)
                dialog = InfoDialog(dict(data, __app__=view), None, self.i18n, False)
                self.addCleanup(dialog.close)
                fields = {label.text(): label for label in dialog.findChildren(QLabel, 'field_value')}
                field = fields[explanation]
                self.assertTrue(field.wordWrap())
                self.assertEqual(field.textFormat(), Qt.PlainText)
                self.assertEqual(fields[data['description']].textFormat(), Qt.PlainText)
