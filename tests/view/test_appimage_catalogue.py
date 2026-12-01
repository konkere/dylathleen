import logging
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QApplication, QLabel, QToolButton, QWidget

from dylathleen.gems.appimage import ROOT_DIR
from dylathleen.gems.appimage.controller import AppImageManager
from dylathleen.gems.appimage.model import AppImage
from dylathleen.view.qt.apps_table import PackagesTable
from dylathleen.view.qt.info import InfoDialog
from dylathleen.view.qt.view_model import PackageView
from dylathleen.view.util.translation import I18n, get_locale_keys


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
        self.table.setRowCount(2)

    def test_unavailable_rows_have_compact_status_wrap_details_and_offer_explicit_source(self):
        rows = (('QOwnNotes', 'catalogue_unsupported', 'https://example.org/obs'),
                ('Plexamp', 'catalogue_no_link', None))
        for row, (name, reason, page) in enumerate(rows):
            with self.subTest(name=name):
                pkg = AppImage(name=name, source_page=page, i18n=self.i18n,
                               description='<p>Notes &amp; tasks</p><p>Second paragraph</p>'
                                           '<script>ignored</script><img src="https://example.org/image">')
                pkg.source_problem = reason
                view = PackageView(pkg, self.i18n)
                view.table_index = row
                self.table._set_col_version(2, view, 800)
                cell = self.table.cellWidget(row, 2)
                self.assertEqual(cell.findChild(QLabel, 'app_version').text(), 'Недоступно')
                explanation = self.i18n[f'appimage.source.{reason}']
                self.assertIn(explanation, cell.toolTip())

                self.table._set_col_installed(7, view)
                source = self.table.cellWidget(row, 7).findChild(QToolButton, 'bt_install_source')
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
