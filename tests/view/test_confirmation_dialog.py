from logging import getLogger
from unittest import TestCase
from unittest.mock import Mock, patch

from PyQt5.QtCore import QPoint, QSize
from PyQt5.QtWidgets import QApplication, QCheckBox, QLabel, QScrollArea, QWidget

from dylathleen.api.abstract.controller import UpgradeRequirement, UpgradeRequirements
from dylathleen.api.abstract.view import UpgradePreview, FormComponent, InputOption, SelectViewType, SingleSelectComponent, TextInputComponent
from dylathleen.context import apply_style_sheet, set_theme
from dylathleen.gems.flatpak.model import FlatpakApplication
from dylathleen.view.core.config import CoreConfigManager
from dylathleen.view.qt.components import to_widget
from dylathleen.view.qt.dialog import ConfirmationDialog
from dylathleen.view.qt.thread import DowngradePackage, UpgradeSelected
from dylathleen.view.qt.upgrade_preview import UpgradeConfirmation
from dylathleen.view.qt.view_model import PackageView
from dylathleen.view.util.translation import I18n, get_locale_keys


class ConfirmationDialogTest(TestCase):

    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication(['test', '-platform', 'offscreen'])

    def _show(self, widgets, body=None):
        i18n = I18n('ru', get_locale_keys('ru')[1], 'en', get_locale_keys('en')[1])
        rendered = [to_widget(widget, i18n) if isinstance(widget, FormComponent) else widget for widget in widgets]
        dialog = ConfirmationDialog('Релизы bin', body, i18n, widgets=rendered, window_cancel=True)
        self.addCleanup(dialog.close)
        dialog.show()
        self.qt.processEvents()
        return dialog.findChild(QScrollArea)

    def test_short_install_forms_fit_without_scrolling(self):
        release = InputOption('v0.29.4', 'v0.29.4')
        scope = InputOption('Пользовательская установка (~/.local/bin)', 'user')
        asset = InputOption('example-v0.29.4-x86_64-unknown-linux-gnu.tar.gz', 'asset')
        for components, body in (
                ([TextInputComponent('URL репозитория', min_width=440)], None),
                ([SingleSelectComponent(SelectViewType.COMBO, 'Релиз', [release], release),
                  SingleSelectComponent(SelectViewType.COMBO, 'Область установки', [scope], scope),
                  TextInputComponent('Имя установленного файла', value='example')], None),
                ([SingleSelectComponent(SelectViewType.COMBO, 'Файл релиза', [asset], asset)],
                 'Выберите файл для example v0.29.4')):
            with self.subTest(fields=len(components), body=body):
                scroll = self._show([FormComponent(components)], body)
                self.qt.processEvents()
                self.assertEqual(scroll.horizontalScrollBar().maximum(), 0)
                self.assertEqual(scroll.verticalScrollBar().maximum(), 0)

    def test_short_install_forms_fit_high_dpi_work_areas(self):
        for screen in (QSize(640, 360), QSize(512, 384), QSize(400, 300)):
            with self.subTest(screen=screen), patch('dylathleen.view.qt.qt_utils.dialog_work_area',
                                                   return_value=screen - QSize(24, 48)):
                self.test_short_install_forms_fit_without_scrolling()

    def test_short_wrapped_warning_fits_with_the_confirmation_icon(self):
        self.addCleanup(apply_style_sheet, self.qt, self.qt.styleSheet())
        set_theme('light', self.qt, getLogger(__name__))
        tr = I18n(*get_locale_keys('ru'), *get_locale_keys('en'))
        scroll = self._show([], tr['action.update.debget_scope'])
        self.qt.processEvents()
        message = scroll.findChild(QLabel, 'confirm_msg')
        self.assertGreaterEqual(message.height(), message.heightForWidth(message.width()))
        self.assertEqual(scroll.verticalScrollBar().maximum(), 0)
        self.assertEqual(scroll.horizontalScrollBar().maximum(), 0)

    def test_content_taller_than_the_screen_is_scrollable(self):
        widget = QWidget()
        widget.setMinimumHeight(self.qt.primaryScreen().availableGeometry().height() * 2)
        scroll = self._show([widget])
        self.assertGreater(scroll.verticalScrollBar().maximum(), 0)

    def test_one_target_shows_local_fields_without_expansion(self):
        tr = I18n(*get_locale_keys('ru'), *get_locale_keys('en'))
        pkg = FlatpakApplication(id='org.app', name='Application', installation='user', version='1',
                                 latest_version='2', description='<p>Summary</p>', installed=True, update=True)
        req = UpgradeRequirement(pkg, required_size=1024, download_is_upper_bound=True)
        card = to_widget(UpgradePreview([req]), tr)
        self.assertIsNone(card.findChild(QCheckBox))
        labels = [label.text() for label in card.findChildren(QLabel)]
        for field in ('Application', 'Flatpak', tr['launcher.user'], '1 → 2', '≤', 'Summary'):
            self.assertIn(field, ' '.join(labels))

    def test_six_package_upgrade_summary_wraps_without_unnecessary_scrollbars(self):
        i18n = I18n(*get_locale_keys('ru'), *get_locale_keys('en'))
        self.addCleanup(apply_style_sheet, self.qt, self.qt.styleSheet())
        set_theme('light', self.qt, getLogger(__name__))
        packages = [
            FlatpakApplication(name=name, id=name, latest_version=version, installed=True, update=True)
            for name, version in (
                ('Firefox', '161.0.1-1'), ('LocalSend', '1.19.0'), ('Fresh', 'v0.5.10'),
                ('Micro', 'v2.0.15'), ('Sunflower', '0.7.65'), ('TurboJedi', '0.21~ubuntu22.04'))
        ]
        parent = QWidget()
        for rows, work_area, needs_scroll in (
                (packages, QSize(1100, 680), False),
                (packages, QSize(1100, 300), True),
                (packages * 6, QSize(1100, 680), True)):
            with self.subTest(rows=len(rows), work_area=work_area):
                requirements = UpgradeRequirements([], [], [UpgradeRequirement(pkg) for pkg in rows], [])
                manager = Mock(get_upgrade_requirements=Mock(return_value=requirements),
                               system_upgrade_targets=Mock(return_value={'deb-get': ['sunflower', 'turbojedi']}))
                worker = UpgradeSelected(manager, Mock(is_available=lambda: True), i18n, parent)
                worker.prepare_packages(PackageView(pkg, i18n) for pkg in rows)
                requests = []
                worker.signal_confirmation.connect(lambda request: (requests.append(request), worker.confirm(False)))
                with patch.object(CoreConfigManager, 'get_config', CoreConfigManager.get_default_config):
                    worker.run()
                request, = requests
                widgets = [to_widget(component, i18n) for component in request['components']]
                dialog = UpgradeConfirmation(request, request['body'], widgets, i18n)
                dialog.resize(work_area)
                self.addCleanup(dialog.close)
                dialog.show()
                self.qt.processEvents()
                scroll = dialog.findChild(QScrollArea)
                note = next(widget for widget in widgets
                            if isinstance(widget, QLabel) and widget.text() == i18n['action.update.debget_scope'])
                preview = next(w for w in widgets if hasattr(w, 'details'))
                self.assertTrue(preview.details.isHidden())
                self.assertTrue(note.isVisible())
                self.assertIn(f'Flatpak: {len(rows)}', preview.findChild(QLabel).text())
                if work_area.height() == 680:
                    self.assertEqual(scroll.verticalScrollBar().maximum(), 0)
                preview.findChild(QCheckBox).click()
                self.qt.processEvents()
                self.qt.processEvents()
                self.assertTrue(preview.details.isVisible())
                rendered_rows = preview.details.findChildren(QWidget, 'upgrade_target')
                self.assertEqual(len(rendered_rows), len(rows))
                for index, (row, pkg) in enumerate(zip(rendered_rows, rows)):
                    self.assertEqual(row.property('alternate'), bool(index % 2))
                    cells = row.findChildren(QLabel)
                    self.assertIn(pkg.name, [cell.text() for cell in cells])
                    self.assertTrue(any(cell.text().startswith('Flatpak') for cell in cells))
                    for cell in cells:
                        if cell.hasHeightForWidth():
                            self.assertGreaterEqual(cell.height(), cell.heightForWidth(cell.width()))
                self.assertEqual(scroll.horizontalScrollBar().maximum(), 0)
                self.assertEqual(scroll.verticalScrollBar().maximum() > 0, needs_scroll)
                self.assertTrue(note.wordWrap())
                self.assertGreaterEqual(note.heightForWidth(note.width()), note.fontMetrics().height())
                self.assertGreaterEqual(note.height(), note.heightForWidth(note.width()))
                top = preview.details.mapTo(scroll.viewport(), QPoint()).y()
                self.assertLess(top, scroll.viewport().height())
                self.assertGreaterEqual(top, 0)
                self.assertEqual(scroll.verticalScrollBar().value(),
                                 min(preview.details.mapTo(scroll.widget(), QPoint()).y(),
                                     scroll.verticalScrollBar().maximum()))
                self.assertLessEqual(dialog.height(), work_area.height())
                dialog.close()

    def test_preview_uses_semantic_roles_for_versions_and_estimates(self):
        tr = I18n(*get_locale_keys('en'), *get_locale_keys('en'))
        pkg = FlatpakApplication(id='org.app', name='Application', installation='user', version='1',
                                 latest_version='2', installed=True, update=True)
        req = UpgradeRequirement(pkg, required_size=1024, download_is_upper_bound=True)
        preview = to_widget(UpgradePreview([req], download='≤ 1 kB', storage='unknown'), tr)
        roles = {label.text(): label.property('detail') for label in preview.findChildren(QLabel)}
        self.assertEqual('muted', roles['org.app'])
        self.assertEqual('muted', roles['1'])
        self.assertEqual('target', roles['2'])
        self.assertEqual('download', roles['Download: ≤ 1 kB'])
        self.assertEqual('muted', roles['Total disk space change: unknown'])

    def test_declined_rollback_is_distinct_from_a_failed_retry(self):
        manager = Mock()
        action = DowngradePackage(manager=manager, i18n={}, pkg=Mock())
        results = []
        action.signal_finished.connect(results.append)
        action.signal_confirmation.connect(lambda _: action.confirm(False))
        manager.downgrade.side_effect = lambda pkg, password, watcher: watcher.request_confirmation('Rollback', None)

        action.run()
        action.pkg = Mock()
        manager.downgrade.side_effect = None
        manager.downgrade.return_value = False
        action.run()

        self.assertEqual([(False, True), (False, False)],
                         [(res['success'], res['cancelled']) for res in results])

    def test_long_prompt_and_password_retry_keep_actions_outside_the_viewport(self):
        from PyQt5.QtWidgets import QLineEdit, QPushButton
        from dylathleen.view.qt.root import RootDialog

        area = QSize(380, 230)
        for lang in ('ru', 'en'):
            tr = I18n(*get_locale_keys(lang), *get_locale_keys('en'))
            with patch('dylathleen.view.qt.qt_utils.dialog_work_area', return_value=area):
                prompt = ConfirmationDialog('Test', 'Long message ' * 500, tr, min_width=900, min_height=600)
                password = RootDialog(tr)
                for dialog in (prompt, password):
                    self.addCleanup(dialog.close)
                    dialog.show()
                    if dialog is password:
                        with patch.object(QApplication, 'restoreOverrideCursor'):
                            password._handle_password_validated(False)
                        self.assertEqual(QLineEdit.Password, password.input_password.echoMode())
                        self.assertTrue(password.label_error.isVisible())
                    self.qt.processEvents()
                    self.assertLessEqual(dialog.width(), area.width())
                    self.assertLessEqual(dialog.height(), area.height())
                    scroll, = dialog.findChildren(QScrollArea)
                    if dialog is prompt:
                        self.assertGreater(scroll.verticalScrollBar().maximum(), 0)
                    for name in ('ok', 'bt_cancel'):
                        button = dialog.findChild(QPushButton, name)
                        self.assertTrue(button.isVisible())
                        self.assertGreater(button.mapTo(dialog, QPoint()).y(), scroll.geometry().bottom())
                    dialog.close()
