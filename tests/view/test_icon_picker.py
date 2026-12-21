import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import patch

from PyQt5.QtCore import QMimeData, QPoint, QSize, Qt, QThreadPool, QUrl
from PyQt5.QtGui import QDragEnterEvent, QDropEvent, QIcon, QImage
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QFileDialog, QMenu, QPushButton

from dylathleen.commons.icons import MAX_LOCAL_BYTES, MAX_SIDE
from dylathleen.commons.icon_import import import_image
from dylathleen.context import apply_style_sheet, set_theme
from dylathleen.view.qt import icon_drop
from dylathleen.view.qt.icon_picker import IconPickerPage
from dylathleen.view.qt.icon_theme import theme_files
from dylathleen.view.qt.inspector import LaunchIcon
from dylathleen.view.qt.package_table_model import PackageColumn
from dylathleen.view.qt.workspace_style import WORKSPACE_PALETTES, apply_workspace_style
from dylathleen.view.util.translation import I18n, get_locale_keys
from tests.view.test_application_icons import IconWindowTest, center, png, sized_png


class IconDropTest(TestCase):
    def test_external_image_rejects_animation_references_and_timeout(self):
        image = png(Qt.green)
        self.assertIsNone(import_image(image[:33] + b'\0\0\0\0acTLabcd' + image[33:], 'png'))
        self.assertIsNone(import_image(image[:-12], 'png'))
        svg = b'<svg xmlns="http://www.w3.org/2000/svg" width="4096" height="32">%s</svg>'
        for content in (b'<animate/>', b'<style>@import "logo.css"</style>',
                        b'<rect fill="url(https://example.invalid/icon)"/>'):
            self.assertIsNone(import_image(svg % content, 'svg'))
        self.assertEqual(256, import_image(svg % b'<rect width="4096" height="32"/>', 'svg').width())
        self.assertIsNotNone(import_image(svg % b'<text x="1" y="12">A</text>', 'svg'))
        with patch('subprocess.run', side_effect=subprocess.TimeoutExpired('decoder', 5)):
            self.assertIsNone(import_image(image, 'png'))

    def test_only_bounded_local_png_and_static_svg_are_rendered(self):
        svg = b'<svg xmlns="http://www.w3.org/2000/svg" width="48" height="48">%s</svg>'
        with TemporaryDirectory() as folder:
            vector = Path(folder) / 'icon.SVG'
            vector.write_bytes(svg % b'<rect width="48" height="48" fill="red"/>')
            self.assertEqual(Qt.red, icon_drop.read_image(vector).pixelColor(20, 20))
            for invalid in (b'<!DOCTYPE svg>' + svg % b'', svg % b'<image href="file:///tmp/icon.png"/>',
                            svg % b'<use href="https://example.invalid/icon.svg"/>',
                            svg.replace(b'48', b'4097') % b'', b'not an icon', png(Qt.blue)):
                vector.write_bytes(invalid)
                self.assertIsNone(icon_drop.read_image(vector))
            raster = Path(folder) / 'icon.png'
            raster.write_bytes(sized_png(MAX_LOCAL_BYTES))
            self.assertEqual(Qt.green, icon_drop.read_image(raster).pixelColor(0, 0))
            with raster.open('ab') as stream:
                stream.write(b'x')
            self.assertIsNone(icon_drop.read_image(raster))
            raster.unlink()
            os.mkfifo(raster)
            self.assertIsNone(icon_drop.read_image(raster))
            self.assertIsNone(icon_drop.read_image(QImage(MAX_SIDE + 1, 1, QImage.Format_RGB32)))


class IconPickerTest(IconWindowTest):
    def setUp(self):
        super().setUp()
        self.panel = self.full_view()
        self.table.set_download_icons(False)
        self.first = self.row()
        self.other = self.row(scope='user')
        (self.directory / 'system').write_bytes(png(Qt.green))
        self.original = self.directory / 'test icon.png'
        self.original.write_bytes(png(Qt.red))
        self.table.update_packages([self.first, self.other])
        self.table.selectRow(0)
        self.settle()

    def open(self):
        self.window.show_icon_picker(self.first)
        self.settle()
        page = self.window.current_page
        self.assertIsInstance(page, IconPickerPage)
        return page

    def wait_drop(self):
        self.assertTrue(QThreadPool.globalInstance().waitForDone(2500))
        self.qt.processEvents()

    def drop(self, target, payload):
        mime = QMimeData()
        if isinstance(payload, Path):
            mime.setUrls([QUrl.fromLocalFile(str(payload))])
        else:
            mime.setImageData(payload)
        for cls in (QDragEnterEvent, QDropEvent):
            event = cls(QPoint(8, 8), Qt.CopyAction | Qt.MoveAction, mime, Qt.LeftButton, Qt.ShiftModifier)
            self.qt.sendEvent(target, event)
            self.assertTrue(event.isAccepted())
            self.assertEqual(Qt.CopyAction, event.dropAction())
        self.wait_drop()
        return self.window.current_page

    def check_row(self, color):
        label = self.table.indexWidget(self.table.model().index(0, PackageColumn.ICON))
        self.assertEqual(color, center(label.pixmap()))
        self.assertEqual(color, center(self.panel.widget().findChild(LaunchIcon).pixmap))
        self.assertIsNone(self.icons.choice(self.other))

    def test_row_context_and_inspector_open_same_page_and_escape_discards_draft(self):
        def choose(menu, pos):
            action, = [a for a in menu.actions() if a.button.text() == self.window.i18n['icons.change']]
            action.trigger()

        with patch.object(QMenu, 'exec_', choose):
            self.table.show_pkg_actions(self.first, context=True)
        page = self.window.current_page
        self.assertIsInstance(page, IconPickerPage)
        self.assertFalse(page.save.isEnabled())
        self.assertFalse(page.reset.isEnabled())
        self.assertIn(str(self.directory / 'system'), page.path.text())
        page.candidate.click()
        self.assertTrue(page.save.isEnabled())
        QTest.keyClick(page.candidate, Qt.Key_Escape)
        self.assertIsNone(self.window.current_page)
        self.assertIs(self.first, self.table.active_package())
        self.panel.widget().findChild(QPushButton, 'inspector_actions').click()
        self.qt.processEvents()
        self.panel.widget().findChild(QPushButton, 'inspector_change_icon').click()
        page = self.window.current_page
        self.assertIsInstance(page, IconPickerPage)
        self.assertFalse(page.save.isEnabled())
        page.candidate.click()
        page.save.click()
        self.finish_choices()
        self.assertIsNone(self.window.current_page)
        self.assertEqual('automatic', self.icons.choice(self.first).source)
        self.check_row(Qt.green)

    def test_inspector_drop_preview_cancel_confirm_and_restore(self):
        self.first.model.can_be_run = lambda: False
        self.panel.render(force=True)
        self.assertFalse(self.panel.widget().findChild(LaunchIcon).isEnabled())
        with patch.object(self.window, 'begin_launch_package') as launch:
            page = self.drop(self.panel.widget().findChild(icon_drop.IconDropTarget), self.original)
            launch.assert_not_called()
        self.assertEqual(2, page.tabs.currentIndex())
        self.assertEqual(Qt.green, center(page.current.pixmap()))
        for label, side in ((page.small, 16), (page.large, 80)):
            self.assertEqual(QSize(side, side), label.size())
            self.assertEqual(Qt.red, center(label.pixmap()))
        self.assertIsNone(self.icons.choice(self.first))
        page.cancel.click()
        self.check_row(Qt.green)
        page = self.open()
        page.tabs.setCurrentIndex(2)
        self.drop(page.target, self.original)
        self.original.unlink()
        page.save.click()
        self.assertFalse(self.window.leave_page())
        self.assertFalse(self.window.close())
        self.finish_choices()
        self.assertIsNone(self.window.current_page)
        self.check_row(Qt.red)
        page = self.open()
        self.assertIn(str(self.original), page.path.text())
        page.reset.click()
        self.assertEqual(Qt.green, center(page.large.pixmap()))
        self.assertEqual(Qt.red, center(page.current.pixmap()))
        page.cancel.click()
        self.check_row(Qt.red)
        page = self.open()
        page.reset.click()
        page.save.click()
        self.finish_choices()
        self.check_row(Qt.green)
        self.assertIsNone(self.icons.choice(self.first))

    def test_file_dialog_and_drop_use_the_same_checked_preview(self):
        page = self.open()
        page.tabs.setCurrentIndex(2)
        vector = self.directory / 'icon.SVG'
        vector.write_bytes(b'<svg xmlns="http://www.w3.org/2000/svg" width="80" height="80">'
                           b'<rect width="80" height="80" fill="blue"/></svg>')
        link = self.directory / 'link.png'
        link.symlink_to(self.original)
        for path, color in ((self.original, Qt.red), (link, None), (vector, Qt.blue)):
            with patch.object(QFileDialog, 'getOpenFileName', return_value=(str(path), '')):
                page.browse.click()
                self.wait_drop()
            self.assertEqual(color is not None, page.save.isEnabled())
            preview = page.large.pixmap().toImage()
            self.drop(page.target, path)
            self.assertEqual(preview, page.large.pixmap().toImage())
            self.assertEqual(color is not None, page.save.isEnabled())
            if color is not None:
                self.assertEqual(color, center(page.small.pixmap()))
        with patch.object(QFileDialog, 'getOpenFileName', return_value=('', '')):
            page.browse.click()
        self.assertEqual(Qt.blue, center(page.large.pixmap()))
        self.assertIsNone(self.icons.choice(self.first))
        page.save.click()
        self.finish_choices()
        self.assertEqual(str(vector), self.icons.choice(self.first).location)
        self.check_row(Qt.blue)

    def test_theme_inheritance_search_preview_and_saved_pixels(self):
        root = self.directory / 'icons'
        for theme, parent, color in (('Primary', 'Parent', Qt.red), ('Parent', 'Primary', Qt.blue),
                                     ('hicolor', '', Qt.yellow), ('Unrelated', '', Qt.gray)):
            folder = root / theme / '96x96/apps'
            folder.mkdir(parents=True)
            (folder.parent.parent / 'index.theme').write_text(
                f'[Icon Theme]\nName={theme}\nInherits={parent}\nDirectories=96x96/apps,../outside\n'
                '[96x96/apps]\nSize=96\nType=Fixed\n')
            (folder / f'{theme}.png').write_bytes(png(color))
            (folder / 'shared.png').write_bytes(png(color))
        files = theme_files('Primary', '', [str(root)], Event())
        self.assertEqual({'Primary', 'Parent', 'hicolor', 'shared'}, set(files))
        self.assertEqual(str(root / 'Primary/96x96/apps/shared.png'), files['shared'])
        self.addCleanup(QIcon.setThemeName, QIcon.themeName())
        self.addCleanup(QIcon.setThemeSearchPaths, QIcon.themeSearchPaths())
        QIcon.setThemeSearchPaths([str(root)])
        QIcon.setThemeName('Primary')
        page = self.open()
        theme = page.theme
        self.assertFalse(theme.started)
        page.tabs.setCurrentWidget(theme)
        theme.search.setText('missing')
        self.wait_drop()
        self.assertTrue(theme.message.isVisible())
        self.assertFalse(page.save.isEnabled())
        theme.search.setText('P')
        theme.grid.setCurrentIndex(theme.model.index(0, 0))
        QTest.keyClick(theme.grid, Qt.Key_Right)
        self.assertEqual('Primary', page.status.text())
        self.assertEqual(Qt.red, center(page.small.pixmap()))
        theme.search.setText('pAR')
        self.assertEqual(['Parent'], theme.model.visible)
        self.qt.processEvents()
        index = theme.model.index(0, 0)
        QTest.mouseClick(theme.grid.viewport(), Qt.LeftButton, pos=theme.grid.visualRect(index).center())
        self.assertEqual('Parent', page.status.text())
        self.assertEqual(Qt.blue, center(page.large.pixmap()))
        self.check_row(Qt.green)
        page.save.click()
        self.finish_choices()
        choice = self.icons.choice(self.first)
        self.assertEqual(('theme', 'Parent'), (choice.source, choice.location))
        QIcon.setThemeName('Unrelated')
        self.icons.request(self.first)
        self.settle()
        self.check_row(Qt.blue)

    def test_reject_remote_multiple_move_and_invalid_and_retry_failed_save(self):
        target = self.panel.widget().findChild(icon_drop.IconDropTarget)
        local = QUrl.fromLocalFile(str(self.original))
        for urls, action in (([local, local], Qt.CopyAction), ([local], Qt.MoveAction),
                             ([QUrl('https://example.invalid/icon.png')], Qt.CopyAction),
                             ([QUrl('file://remote/icon.png')], Qt.CopyAction)):
            mime = QMimeData()
            mime.setUrls(urls)
            event = QDragEnterEvent(QPoint(1, 1), action, mime, Qt.LeftButton, Qt.NoModifier)
            self.qt.sendEvent(target, event)
            self.assertFalse(event.isAccepted())
        self.original.write_bytes(b'bad')
        page = self.drop(target, self.original)
        self.assertFalse(page.save.isEnabled())
        self.assertEqual(self.window.i18n['icons.invalid'], page.status.text())
        self.drop(page.target, QImage.fromData(png(Qt.blue)))
        with patch.object(self.icons.choices, 'save', side_effect=OSError):
            page.save.click()
            self.finish_choices()
        self.assertTrue(page.error.isVisible())
        self.assertTrue(page.save.isEnabled())
        self.assertIsNone(self.icons.choice(self.first))
        page.save.click()
        self.finish_choices()
        self.check_row(Qt.blue)

    def test_late_image_cannot_replace_newer_preview_or_cross_installations(self):
        page = self.open()
        delayed = Event()

        def delayed_image(payload):
            delayed.wait(2)
            return QImage(str(payload))

        with patch.object(icon_drop, 'read_image', side_effect=delayed_image):
            page._drop(self.original)
            page.candidate.click()
            delayed.set()
            self.wait_drop()
        self.assertEqual(Qt.green, center(page.large.pixmap()))
        self.first.model.installation = 'user'
        page.save.click()
        self.assertTrue(page.error.isVisible())
        self.assertIsNone(self.icons.choice(self.other))
        page.cancel.click()
        self.window.show_icon_picker(self.row())
        self.assertIsNone(self.window.current_page)

    def test_layout_in_both_languages_and_every_theme(self):
        self.addCleanup(self.qt.setPalette, self.qt.palette())
        self.addCleanup(apply_style_sheet, self.qt, self.qt.styleSheet())
        self.window.resize(820, 550)
        for language in ('ru', 'en'):
            self.window.i18n = I18n(*get_locale_keys(language), *get_locale_keys('en'))
            page = self.open()
            for theme in WORKSPACE_PALETTES:
                set_theme(theme, self.qt, self.window.logger)
                apply_workspace_style(self.window, theme)
                for index in (0, 1, 2):
                    with self.subTest(language=language, theme=theme, tab=index):
                        page.tabs.setCurrentIndex(index)
                        QTest.qWait(20)
                        self.assertEqual(0, page.form.horizontalScrollBar().maximum())
                        self.assertEqual(0, page.form.verticalScrollBar().maximum())
                        for button in (page.reset, page.cancel, page.save, page.candidate):
                            self.assertGreaterEqual(button.width(), button.sizeHint().width())
                        self.assertLess(page.reset.geometry().right(), page.cancel.x())
                        self.assertLess(page.cancel.geometry().right(), page.save.x())
            page.cancel.click()
