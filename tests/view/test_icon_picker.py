import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import patch

from requests import Response
from PyQt5.QtCore import QMimeData, QPoint, QSize, Qt, QThreadPool, QUrl
from PyQt5.QtGui import QDragEnterEvent, QDropEvent, QIcon, QImage
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QFileDialog, QMenu, QPushButton, QToolButton

from dylathleen.api.abstract.controller import UpgradeRequirement
from dylathleen.api.abstract.view import InputOption, MultipleSelectComponent, UpgradePreview
from dylathleen.commons.app_launch import ApplicationLauncher
from dylathleen.commons.desktop_entry import DesktopCatalogue, LaunchCommand
from dylathleen.commons.icon_import import import_image
from dylathleen.commons.icons import MAX_LOCAL_BYTES, MAX_SIDE, decode
from dylathleen.context import apply_style_sheet, set_theme
from dylathleen.gems.appimage.model import AppImage
from dylathleen.gems.bin.icons import ReleaseIcon
from dylathleen.gems.bin.model import BinApplication
from dylathleen.gems.debget.model import DebGetApplication
from dylathleen.gems.snap.model import SnapApplication
from dylathleen.gems.snap.snapd import SnapdClient
from dylathleen.view.qt import icon_drop
from dylathleen.view.qt.application_icons import theme_override
from dylathleen.view.qt.components import CheckboxQt
from dylathleen.view.qt.icon_picker import IconPickerPage
from dylathleen.view.qt.icon_theme import CONTEXTS, ThemeIcon, theme_files
from dylathleen.view.qt.inspector import LaunchIcon
from dylathleen.view.qt.package_table_model import PackageColumn
from dylathleen.view.qt.upgrade_preview import UpgradePreviewQt
from dylathleen.view.qt.view_model import PackageView
from dylathleen.view.qt.workspace_style import WORKSPACE_PALETTES, apply_workspace_style
from dylathleen.view.util.translation import I18n, get_available_keys, get_locale_keys
from tests.view.test_application_icons import IconWindowTest, center, png, sized_png

SYMBOL = (b'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
          b'width="64" height="32" viewBox="0 0 64 32">'
          b'<defs><symbol id="tile" viewBox="0 0 16 16"><rect width="16" height="16" fill="red"/>'
          b'</symbol></defs><use x="16" width="32" height="32" xlink:href="#tile"/></svg>')


class IconDropTest(TestCase):
    def test_theme_pattern_with_inline_png_is_isolated_from_file_import(self):
        from base64 import b64encode
        tile = b'data:image/png;base64,' + b64encode(png(Qt.red))
        svg = (b'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
               b'width="32" height="32"><defs><image id="tile" width="32" height="32" xlink:href="'
               + tile + b'"/><pattern id="pattern0" patternUnits="userSpaceOnUse" width="32" height="32">'
               b'<use xlink:href="#tile"/></pattern></defs>'
               b'<rect width="32" height="32" style="fill:url(#pattern0)"/></svg>')
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'pattern.svg'
            path.write_bytes(svg)
            image = theme_override(path)
            self.assertEqual(Qt.red, image.pixelColor(128, 128))
            self.assertIsNone(import_image(svg, 'svg'))
            self.assertIsNone(decode(svg))
            for invalid in (b'file:///tmp/icon.png', b'https://example.invalid/icon.png',
                            b'data:image/png;base64,!', b'data:image/png;base64,' + b64encode(SYMBOL)):
                path.write_bytes(svg.replace(tile, invalid))
                self.assertTrue(theme_override(path).isNull())

    def test_compact_arc_flags_keep_the_rest_of_the_svg_path(self):
        # A radius pair, zero rotation, two zero flags and x=6 written without spaces.
        svg = (b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16">'
               b'<path d="M2 4A2 2 0 006 4V14H2Z" fill="red"/></svg>')
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'compact.svg'
            path.write_bytes(svg)
            image = theme_override(path)
            self.assertIsNotNone(image)
            self.assertEqual(Qt.red, image.pixelColor(image.width() // 4, image.height() // 2))
            self.assertEqual(image, import_image(svg, 'svg'))
            self.assertEqual(image, decode(svg))
            self.assertEqual(path.read_bytes(), svg)
            # Adwaita also omits the separator between fractional radii.
            path.write_bytes(svg.replace(b'A2 2 0 006 4', b'a.5.5 0 104 0'))
            compact = theme_override(path)
            self.assertIsNotNone(compact)
            self.assertEqual(Qt.red, compact.pixelColor(compact.width() // 4, compact.height() // 2))
            path.write_bytes(svg.replace(b'006 4', b'0 0 6 4'))
            self.assertIsNone(theme_override(path))
        self.assertIsNone(decode(svg.replace(b'</svg>', b'<image href="file:///tmp/icon.png"/></svg>')))

    def test_symbol_viewbox_and_references_render_only_for_safe_bounded_svg(self):
        image = import_image(SYMBOL, 'svg')
        self.assertEqual(QSize(256, 128), image.size())
        self.assertEqual(Qt.red, image.pixelColor(128, 64))
        self.assertEqual(0, image.pixelColor(12, 64).alpha())
        self.assertEqual(image, decode(SYMBOL))
        self.assertIsNone(decode(SYMBOL, limit=len(SYMBOL) - 1))
        for invalid in (SYMBOL.replace(b'#tile', b'file:///tmp/other.svg#tile'),
                        SYMBOL.replace(b'width="64"', b'width="4097"'),
                        SYMBOL.replace(b'</svg>', b'<animate/></svg>'),
                        SYMBOL.replace(b'</svg>', b'<image href="https://invalid.example"/></svg>'),
                        b'<!DOCTYPE svg>' + SYMBOL, SYMBOL[:-3]):
            self.assertIsNone(import_image(invalid, 'svg'))
            self.assertIsNone(decode(invalid))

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
        # Use the actual profile layout under an isolated home so the
        # post-save directory check exercises the same boundary as the owner.
        from dylathleen.commons.icon_choices import IconChoices, get_profile
        env = patch.dict(os.environ, HOME=str(self.directory))
        env.start()
        self.addCleanup(env.stop)
        get_profile().data_dir = self.directory / '.local/share/dylathleen'
        self.icons.choices = IconChoices()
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

    def alternatives(self, model):
        self.first = PackageView(model, self.window.i18n)
        self.table.update_packages([self.first])
        self.table.selectRow(0)
        self.settle()
        page = self.open()
        self.wait_drop()
        self.assertFalse(page.discovering)
        return page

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

    def test_reset_waits_for_receipt_and_explains_a_stale_panel_icon(self):
        for result in ('deferred', 'blocked', 'dynamic', 'restored'):
            with self.subTest(result=result), patch('dylathleen.session.feedback.statuses') as statuses:
                page = self.open()
                statuses.return_value = {page.key: 'direct'}
                self.drop(page.target, self.original)
                page.save.click()
                self.finish_choices()
                page = self.open()
                page.reset.click()
                statuses.return_value = {page.key: result}
                page.save.click()
                self.finish_choices()
                self.assertIsNone(self.icons.choice(self.first))
                if result == 'restored':
                    self.assertIsNone(self.window.current_page)
                else:
                    self.assertTrue(page.finalized)
                    self.assertTrue(page.error.isVisible())
                    self.assertEqual(page.i18n['icons.window.' + result], page.error.text())
                    self.assertEqual(Qt.green, center(page.current.pixmap()))
                    self.assertFalse(page.save.isEnabled())
                    page.cancel.click()
                self.check_row(Qt.green)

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

    def test_ambiguous_desktop_icons_are_manual_choices_without_selecting_a_launcher(self):
        package = DebGetApplication('demo', None, ('1', 'installed'), 'github', None, {})
        package.architecture = 'amd64'
        files = []
        for name, color in (('main', Qt.red), ('tray', Qt.blue), ('also-tray', Qt.blue)):
            path = self.directory / (name + '.desktop')
            icon = self.directory / (name.removeprefix('also-') + '.png')
            icon.write_bytes(png(color))
            path.write_text(f'[Desktop Entry]\nType=Application\nName={name}\nExec=/bin/true\nIcon={icon}\n')
            files.append(str(path))
        ApplicationLauncher({}).populate(package, DesktopCatalogue((self.directory,)), {}, files=files)
        self.assertIsNone(package.get_local_icons())
        page = self.alternatives(package)
        self.assertEqual(2, page.found.count())
        self.assertIs(self.icons.placeholder, self.icons.icon(self.first))
        self.assertFalse(page.save.isEnabled())
        for i in range(page.found.count()):
            item = page.found.item(i)
            self.assertIn(self.window.i18n['launch.desktop'], item.text())
            if 'tray.png' in item.text():
                page.found.setCurrentItem(item)
        self.assertEqual(Qt.blue, center(page.large.pixmap()))
        self.assertEqual(Qt.blue, center(page.small.pixmap()))
        self.assertIsNone(self.icons.choice(self.first))
        page.save.click()
        self.finish_choices()
        self.assertEqual('desktop', self.icons.choice(self.first).source)
        self.assertEqual(str(self.directory / 'tray.png'), self.icons.choice(self.first).location)
        self.assertIsNone(package.get_local_icons())
        self.assertFalse(package.can_be_run())
        self.check_row(Qt.blue)

    def test_repository_candidates_respect_offline_and_do_not_replace_automatic_icon(self):
        package = BinApplication('/usr/bin/demo', {'url': 'github.com/example/demo', 'version': 'v1'},
                                 False, self.window.i18n)
        location = 'github.com/example/demo@v1/logo.png'
        self.table.icon_cache.set_expiration(60)
        with (patch('dylathleen.gems.bin.icons.CACHE_DIR', str(self.directory)),
              patch.object(ReleaseIcon, 'alternatives', return_value=[(location, png(Qt.red))]) as alternatives,
              patch.object(ReleaseIcon, 'download') as download):
            page = self.alternatives(package)
            self.assertEqual(0, page.found.count())
            page.cancel.click()
            self.window.context.internet_checker.offline = True
            self.table.set_download_icons(True)
            page = self.open()
            self.wait_drop()
            alternatives.assert_not_called()
            page.cancel.click()
            self.window.context.internet_checker.offline = False
            page = self.open()
            self.wait_drop()
            self.assertEqual(1, page.found.count())
            page.found.setCurrentRow(0)
            self.assertIn(location, page.status.text())
            self.assertEqual(Qt.red, center(page.small.pixmap()))
            page.cancel.click()
            self.assertIsNone(self.icons.choice(self.first))
            self.assertIs(self.icons.placeholder, self.icons.icon(self.first))
            self.window.context.internet_checker.offline = True
            page = self.open()
            self.wait_drop()
            self.assertEqual(1, page.found.count())
            alternatives.assert_called_once()
            download.assert_not_called()

    def test_flatpak_alternatives_keep_the_scope_and_branch_of_the_selected_installation(self):
        root = self.directory / 'flatpak'
        model = self.first.model
        branch = root / 'app' / model.id / model.arch / model.branch
        active = branch / ('a' * 64)
        path = active / 'files/share/app-info/icons/flatpak/128x128' / (model.id + '.png')
        path.parent.mkdir(parents=True)
        path.write_bytes(png(Qt.blue))
        (branch / 'active').symlink_to(active)
        with patch.dict(os.environ, FLATPAK_SYSTEM_DIR=str(root), FLATPAK_USER_DIR=str(self.directory / 'empty')):
            page = self.alternatives(model)
            self.assertEqual(Qt.green, center(page.current.pixmap()))
            self.assertEqual(1, page.found.count())
            page.found.setCurrentRow(0)
            self.assertIn('AppStream', page.status.text())
            self.assertEqual(Qt.blue, center(page.large.pixmap()))
            page.cancel.click()
            self.assertEqual(0, self.alternatives(self.other.model).found.count())

    def test_snap_uses_only_validated_desktops_of_its_instance(self):
        active = self.directory / 'player/42'
        active.mkdir(parents=True)
        (active.parent / 'current').symlink_to(active)
        model = SnapApplication(name='player', id='store', app=True, installed=True, rev='42',
                                icon_url='/v2/icons/player/icon')
        commands = []
        for name, instance in (('one', 'player'), ('two', 'another')):
            path = active / (name + '.png')
            path.write_bytes(png(Qt.blue))
            entry = self.directory / (name + '.desktop')
            entry.write_text(f'[Desktop Entry]\nType=Application\nIcon={path}\n'
                             f'X-SnapInstanceName={instance}\nX-SnapAppName={name}\n')
            commands.append((name, LaunchCommand((), False, 'snap', str(entry), selector='player.' + name)))
        model.launch_choices = tuple(commands)
        with (patch('dylathleen.api.abstract.model.CACHE_DIR', str(self.directory)),
              patch('dylathleen.gems.snap.snap.SNAP_MOUNTS', (self.directory,)),
              patch('dylathleen.gems.snap.icons.DESKTOP_DIR', self.directory),
              patch.object(SnapdClient, 'icon', return_value=png(Qt.red)) as socket):
            page = self.alternatives(model)
            socket.assert_called_once()
            self.assertEqual(Qt.red, center(page.current.pixmap()))
            self.assertEqual(1, page.found.count())
            self.assertIn('one.png', page.found.item(0).text())

    def test_snap_panel_png_is_a_manual_choice_only_for_a_matching_gtk_lookup(self):
        from dylathleen.commons.app_launch import LaunchState
        from dylathleen.commons.window_target import Target

        model = SnapApplication(name='player-desktop', id='store', app=True, installed=True, rev='42',
                                icon_url='/v2/icons/player-desktop/icon')
        model.launch_state = LaunchState(LaunchCommand((), False, 'snap', '/demo.desktop', selector=model.name))
        target = Target('snap', self.directory, label='Player')
        binary = target.path / 'bin/Player'
        binary.parent.mkdir()
        binary.write_bytes(b'fixture')
        binary.chmod(0o755)
        path = self.directory / 'data/icons/Player.png'
        path.parent.mkdir(parents=True)
        original = png(Qt.blue)
        path.write_bytes(original)
        paths = {'16': str(path), '32': str(path)}
        with (patch.dict(os.environ, HOME=str(self.directory), XDG_DATA_HOME=str(self.directory / 'data')),
              patch('dylathleen.api.abstract.model.CACHE_DIR', str(self.directory)),
              patch('dylathleen.commons.window_icons.identify', return_value=target),
              patch('dylathleen.commons.window_icons.probe', return_value=dict(paths=paths)),
              patch.object(SnapdClient, 'icon', return_value=png(Qt.red))):
            page = self.alternatives(model)
            self.assertEqual(Qt.red, center(page.current.pixmap()))
            self.assertEqual(1, page.found.count())
            self.assertIn(str(path), page.found.item(0).text())
            page.found.setCurrentRow(0)
            self.assertEqual(Qt.blue, center(page.large.pixmap()))
            page.cancel.click()
            self.assertEqual(original, path.read_bytes())
            paths.pop('16')
            self.assertEqual(0, self.alternatives(model).found.count())

    def test_appimage_catalogue_alternative_never_overwrites_the_bundled_icon(self):
        url = 'https://appimage.github.io/database/Test/icons/demo.png'
        model = AppImage(name='Demo', installed=True, install_id='demo', icon_path=str(self.original),
                         url_icon=url, i18n=self.window.i18n)
        response = Response()
        response.status_code = 200
        response._content = png(Qt.blue)
        response._content_consumed = True
        self.table.set_download_icons(True)
        with patch('requests.Session.get', return_value=response) as get:
            page = self.alternatives(model)
            self.assertEqual(1, page.found.count())
            self.assertEqual(url, get.call_args.args[0])
            self.assertFalse(get.call_args.kwargs['allow_redirects'])
            page.found.setCurrentRow(0)
            self.assertEqual(Qt.blue, center(page.large.pixmap()))
            self.assertEqual(Qt.red, center(page.current.pixmap()))
            page.save.click()
            self.finish_choices()
            self.assertEqual(url, self.icons.choice(self.first).location)
            self.assertEqual(png(Qt.red), self.original.read_bytes())

    def test_categories_follow_the_winning_theme_file_including_scaled_and_missing_contexts(self):
        root = self.directory / 'icons'
        for theme, parent, folders in (
                ('Primary', 'Parent', [('devices', 'Applications', ['app', 'shared']),
                                       ('empty', 'Status', []), ('custom', 'Unknown', ['custom'])]),
                ('Parent', '', [('apps', 'Devices', ['shared', 'drive']), ('scaled', 'MimeTypes', ['document'])]),
                ('hicolor', '', [('no-context', '', ['fallback'])])):
            index = [f'[Icon Theme]\nName={theme}\nInherits={parent}',
                     'Directories=' + ','.join(folder for folder, _, _ in folders if folder != 'scaled'),
                     'ScaledDirectories=scaled']
            for folder, context, names in folders:
                path = root / theme / folder
                path.mkdir(parents=True)
                index.append(f'[{folder}]\nSize=32')
                if context:
                    index.append('Context=' + context)
                for name in names:
                    (path / (name + '.png')).write_bytes(png(Qt.blue))
            (root / theme / 'index.theme').write_text('\n'.join(index))
        files = theme_files('Primary', '', [str(root)], Event())
        self.assertEqual({'app': 'applications', 'shared': 'applications', 'drive': 'devices',
                          'document': 'mimetypes', 'custom': 'other', 'fallback': 'other'},
                         {name: icon.category for name, icon in files.items()})

        self.window.i18n = I18n(*get_locale_keys('ru'), *get_locale_keys('en'))
        page = self.open()
        theme = page.theme
        with patch('dylathleen.view.qt.icon_theme.theme_files', return_value=files):
            page.tabs.setCurrentWidget(theme)
            theme.search.setText('A')
            self.wait_drop()
        bar = theme.categories
        self.assertEqual(['Все', 'Приложения', 'Устройства', 'Типы файлов', 'Прочие'],
                         [bar.tabText(i) for i in range(bar.count())])
        self.assertEqual(0, bar.currentIndex())
        self.assertEqual(['app', 'fallback', 'shared'], theme.model.visible)
        QTest.mouseClick(bar, Qt.LeftButton, pos=bar.tabRect(1).center())
        self.assertEqual(['app', 'shared'], theme.model.visible)
        QTest.keyClick(bar, Qt.Key_Right)
        self.assertTrue(theme.message.isVisible())
        self.assertEqual('A', theme.search.text())
        bar.setCurrentIndex(4)
        self.assertEqual(['fallback'], theme.model.visible)
        bar.setCurrentIndex(0)
        self.assertEqual(['app', 'fallback', 'shared'], theme.model.visible)
        theme.search.clear()
        grouped = []
        for tab in range(1, bar.count()):
            bar.setCurrentIndex(tab)
            grouped.extend(theme.model.visible)
        bar.setCurrentIndex(0)
        self.assertEqual(sorted(files), sorted(grouped))
        self.assertEqual(sorted(files), theme.model.visible)
        self.assertFalse(page.save.isEnabled())

    def test_category_arrows_scroll_only_the_second_row_and_inactive_pages_reclaim_its_height(self):
        self.window.i18n = I18n(*get_locale_keys('ru'), *get_locale_keys('en'))
        self.window.resize(820, 550)
        page = self.open()
        theme = page.theme
        bar = theme.categories
        initial = page.tabs.height()
        files = {f'example-{key}': ThemeIcon(str(self.original), key) for key in CONTEXTS}
        with patch('dylathleen.view.qt.icon_theme.theme_files', return_value=files):
            page.tabs.setCurrentWidget(theme)
            self.wait_drop()
        QTest.qWait(30)
        self.assertTrue(bar.isVisible())
        self.assertLess(bar.geometry().bottom(), theme.search.y())
        self.assertGreater(page.tabs.height(), initial)
        arrows = {b.arrowType(): b for b in bar.findChildren(QToolButton) if b.isVisible()}
        forward, back = arrows[Qt.RightArrow], arrows[Qt.LeftArrow]
        self.assertFalse(back.isEnabled())
        for _ in range(bar.count()):
            if not forward.isEnabled():
                break
            QTest.mouseClick(forward, Qt.LeftButton)
        self.assertTrue(back.isEnabled())
        self.assertLess(bar.tabRect(bar.count() - 1).right(), back.x())
        QTest.mouseClick(bar, Qt.LeftButton, pos=bar.tabRect(bar.count() - 1).center())
        self.assertEqual(['example-other'], theme.model.visible)
        self.assertEqual(0, page.form.horizontalScrollBar().maximum())
        self.assertEqual(0, page.form.verticalScrollBar().maximum())
        for tab in (2, 0):
            page.tabs.setCurrentIndex(tab)
            self.qt.processEvents()
            self.assertFalse(bar.isVisible())
            self.assertEqual(initial, page.tabs.height())
        page.tabs.setCurrentWidget(theme)
        self.assertEqual(['example-other'], theme.model.visible)
        self.assertTrue(bar.isVisible())

    def test_symbols_in_the_automatic_icon_and_read_only_package_previews(self):
        path = self.directory / 'demo.svg'
        path.write_bytes(SYMBOL)
        package = AppImage(name='Demo', installed=True, install_id='demo', icon_path=str(path),
                           i18n=self.window.i18n)
        page = self.alternatives(package)
        self.assertEqual(Qt.red, center(page.current.pixmap()))
        preview = UpgradePreviewQt(UpgradePreview([UpgradeRequirement(package)]), self.window.i18n)
        option = InputOption('Demo', None, icon_path=str(path), read_only=True)
        box = CheckboxQt(option, MultipleSelectComponent('', [option]), None)
        self.wait_drop()
        self.assertEqual(Qt.red, center(preview.image.pixmap()))
        self.assertEqual(Qt.red, center(box.icon().pixmap(16)))
        self.assertEqual(SYMBOL, path.read_bytes())

    def test_theme_symbols_bypass_qt_and_late_results_do_not_replace_a_new_draft(self):
        path = self.directory / 'symbol.svg'
        path.write_bytes(SYMBOL)
        files = {key: ThemeIcon(str(path), 'applications') for key in ('one', 'two')}
        page = self.open()
        theme = page.theme
        with patch('dylathleen.view.qt.icon_theme.theme_files', return_value=files):
            page.tabs.setCurrentWidget(theme)
            self.wait_drop()
        theme.grid.setCurrentIndex(theme.model.index(0, 0))
        theme.search.setText('two')
        self.wait_drop()
        self.assertEqual('one', page.status.text())
        self.assertEqual(Qt.red, center(page.large.pixmap()))
        self.assertEqual(Qt.red, center(page.small.pixmap()))
        theme.grid.setCurrentIndex(theme.model.index(0, 0))
        page._drop(self.original)
        self.wait_drop()
        self.assertEqual(str(self.original), page.status.text())
        self.assertEqual(SYMBOL, path.read_bytes())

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
        self.assertEqual(str(root / 'Primary/96x96/apps/shared.png'), files['shared'].path)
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
        self.wait_drop()
        self.assertEqual('Primary', page.status.text())
        self.assertEqual(Qt.red, center(page.small.pixmap()))
        theme.search.setText('pAR')
        self.assertEqual(['Parent'], theme.model.visible)
        self.qt.processEvents()
        index = theme.model.index(0, 0)
        QTest.mouseClick(theme.grid.viewport(), Qt.LeftButton, pos=theme.grid.visualRect(index).center())
        self.wait_drop()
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

    def test_switch_to_file_before_first_layout_does_not_keep_provisional_path_height(self):
        long_path = self.directory / ('application-' * 10 + '.png')
        long_path.write_bytes(png(Qt.blue))
        self.first.model.get_disk_icon_path.return_value = str(long_path)
        self.icons.request(self.first)
        self.settle()
        self.window.i18n = I18n(*get_locale_keys('ru'), *get_locale_keys('en'))
        self.window.show_icon_picker(self.first)
        page = self.window.current_page
        page.tabs.setCurrentWidget(page.target)
        QTest.qWait(50)
        self.assertIn(str(long_path), page.path.text())
        self.assertEqual(0, page.form.verticalScrollBar().maximum())
        self.assertEqual(0, page.form.horizontalScrollBar().maximum())
        self.assertTrue(page.form.viewport().rect().contains(
            page.large.mapTo(page.form.viewport(), page.large.rect().bottomRight())))

    def menu_source(self):
        from tests.common.test_menu_icons import export
        root = self.directory / 'flatpak'
        home = self.directory / 'home'
        home.mkdir()
        env = patch.dict(os.environ, XDG_DATA_HOME=str(home), FLATPAK_SYSTEM_DIR=str(root),
                         XDG_DATA_DIRS=str(root / 'exports/share'))
        env.start()
        self.addCleanup(env.stop)
        source = export(root, self.first.model)
        return source, home / 'applications' / source.name

    def test_follow_menu_replacement_disable_and_reset(self):
        source, target = self.menu_source()
        original = source.read_bytes()
        page = self.open()
        self.assertFalse(page.menu.isChecked())
        page.menu.click()
        self.assertFalse(page.save.isEnabled())
        page.candidate.click()
        page.cancel.click()
        self.assertFalse(target.exists())
        page = self.open()
        page.candidate.click()
        page.menu.click()
        page.save.click()
        self.finish_choices()
        self.assertIsNone(self.window.current_page)
        self.assertIn(self.icons.choice(self.first).filename, target.read_text())
        page = self.open()
        self.assertTrue(page.menu.isChecked())
        self.drop(page.target, self.original)
        page.save.click()
        self.finish_choices()
        self.check_row(Qt.red)
        choice = self.icons.choice(self.first)
        self.assertIn(choice.filename, target.read_text())
        page = self.open()
        page.menu.click()
        self.assertTrue(page.save.isEnabled())
        page.save.click()
        self.finish_choices()
        self.assertFalse(target.exists())
        self.check_row(Qt.red)
        self.assertEqual(choice.digest, self.icons.choice(self.first).digest)
        page = self.open()
        self.assertFalse(page.menu.isChecked())
        page.menu.click()
        page.save.click()
        self.finish_choices()
        self.assertIn(choice.filename, target.read_text())
        page = self.open()
        page.reset.click()
        self.assertFalse(page.menu.isChecked())
        self.assertFalse(page.menu.isEnabled())
        page.save.click()
        self.finish_choices()
        self.assertFalse(target.exists())
        self.assertEqual(original, source.read_bytes())
        self.check_row(Qt.green)

    def test_pending_lower_change_needs_confirmation_and_can_be_declined(self):
        self.window.resize(820, 550)
        source, target = self.menu_source()
        page = self.open()
        page.candidate.click()
        page.menu.click()
        page.save.click()
        self.finish_choices()
        source.write_text(source.read_text().replace('%U', '--updated %U'))
        page = self.open()
        self.wait_drop()
        self.assertTrue(page.menu_note.isVisible())
        QTest.qWait(30)
        self.assertEqual(0, page.form.horizontalScrollBar().maximum())
        self.assertEqual(0, page.form.verticalScrollBar().maximum())
        self.assertGreaterEqual(page.menu_note.height(), page.menu_note.heightForWidth(page.menu_note.width()))
        self.assertTrue(page.save.isEnabled())
        page.cancel.click()
        self.assertNotIn('--updated', target.read_text())
        page = self.open()
        self.wait_drop()
        page.save.click()
        self.finish_choices()
        self.assertIn('--updated', target.read_text())
        self.assertIsNone(self.window.current_page)

    def test_reset_after_external_edit_keeps_the_foreign_launcher_and_its_png(self):
        _, target = self.menu_source()
        page = self.open()
        self.drop(page.target, self.original)
        page.menu.click()
        page.save.click()
        self.finish_choices()
        png_path = self.icons.choices.directory / self.icons.choice(self.first).filename
        edited = target.read_bytes() + b'# edited\n'
        target.write_bytes(edited)
        page = self.open()
        self.wait_drop()
        self.assertTrue(page.menu_note.isVisible())
        page.reset.click()
        page.save.click()
        self.finish_choices()
        self.assertTrue(page.error.isVisible())
        self.assertEqual(edited, target.read_bytes())
        self.assertTrue(png_path.is_file())
        self.assertIsNone(self.icons.choice(self.first))
        page.cancel.click()
        self.check_row(Qt.green)

    def test_conflicting_user_file_preserves_personal_choice_and_shows_warning(self):
        _, target = self.menu_source()
        target.parent.mkdir(parents=True)
        target.write_text('user edit')
        page = self.open()
        self.drop(page.target, self.original)
        page.menu.click()
        page.save.click()
        self.finish_choices()
        self.assertTrue(page.error.isVisible())
        self.assertIn(page.i18n['icons.menu.saved'], page.error.text())
        page._updated(self.first)
        self.assertFalse(page.reset.isEnabled())
        self.assertFalse(page.save.isEnabled())
        self.assertFalse(page.menu.isChecked())
        self.assertEqual('user edit', target.read_text())
        page.cancel.click()
        self.check_row(Qt.red)

    def test_save_with_no_open_window_checks_storage_and_preserves_choice(self):
        from dylathleen.commons.icon_choices import IconChoices, get_profile
        with TemporaryDirectory(dir='/tmp') as tmp, patch.dict(os.environ, HOME=tmp):
            root = Path(tmp) / '.local/share'
            root.mkdir(parents=True)
            root.chmod(0o775)
            root.parent.chmod(0o775)
            Path(tmp).chmod(0o750)
            get_profile().data_dir = root / 'dylathleen'
            self.icons.choices = IconChoices()
            page = self.open()
            self.drop(page.target, self.original)
            from dylathleen.session.feedback import Blocked
            with patch('dylathleen.session.feedback.statuses', return_value={}), patch(
                    'dylathleen.session.feedback.storage_issue', return_value=Blocked('writable', str(root), '0775')):
                page.save.click()
                self.finish_choices()
            self.assertTrue(page.finalized)
            self.assertTrue(page.error.isVisible())
            for value in (page.i18n['icons.menu.saved'], page.i18n['icons.storage_blocked'],
                          page.i18n['icons.window.writable'], str(root), '0775'):
                self.assertIn(value, page.error.text())
            self.assertEqual(Qt.red, self.icons.choices.load(page.key)[1].pixelColor(0, 0))
            self.assertEqual(0o775, root.stat().st_mode & 0o777)
            self.assertFalse(page.save.isEnabled())
            page.cancel.click()
            self.check_row(Qt.red)

    def test_direct_refusal_shows_details_and_does_not_publish_gtk(self):
        from dylathleen.session.feedback import Blocked
        self.window.resize(820, 550)
        page = self.open()
        self.drop(page.target, self.original)
        refusal = Blocked('owner', '/tmp/<x>/data', 'UID 1, GID 2, 0755')
        with patch('dylathleen.session.feedback.statuses', return_value={page.key: refusal}), \
                patch('dylathleen.commons.window_icons.sync') as sync:
            page.save.click()
            self.finish_choices()
        sync.assert_not_called()
        self.assertIn(page.i18n['icons.storage_blocked'], page.error.text())
        self.assertIn(refusal.path, page.error.text())
        self.assertIn(refusal.details, page.error.text())
        self.assertIn('&lt;x&gt;', self.icons.window_tooltip(self.first, page.i18n))
        self.assertIsNone(self.icons.window_status(self.other))
        self.assertEqual(0, page.form.horizontalScrollBar().maximum())
        self.assertEqual(0, page.form.verticalScrollBar().maximum())
        page.cancel.click()
        self.check_row(Qt.red)

    def test_dynamic_window_and_menu_conflict_are_reported_together(self):
        _, target = self.menu_source()
        target.parent.mkdir(parents=True)
        target.write_text('user edit')
        page = self.open()
        self.drop(page.target, self.original)
        page.menu.click()
        with patch('dylathleen.session.feedback.statuses', return_value={page.key: 'dynamic'}), \
                patch('dylathleen.commons.window_icons.sync') as sync:
            page.save.click()
            self.finish_choices()
        sync.assert_not_called()
        self.assertIn(page.i18n['icons.menu.saved'], page.error.text())
        self.assertIn(page.i18n['icons.window.dynamic'], page.error.text())
        self.assertGreaterEqual(len(page.error.text().splitlines()), 3)
        self.assertEqual('user edit', target.read_text())
        self.assertFalse(page.menu.isChecked())
        page.cancel.click()
        self.check_row(Qt.red)

    def test_window_icon_status_fits_the_picker_and_follows_the_installation(self):
        from dylathleen.commons.window_icons import Issue

        self.window.resize(820, 550)
        for language in sorted(get_available_keys()):
            self.window.i18n = I18n(*get_locale_keys(language), *get_locale_keys('en'))
            page = self.open()
            page.tabs.setCurrentIndex(1)
            for status in (k.removeprefix('icons.window.') for k in page.i18n.current if k.startswith('icons.window.')):
                with self.subTest(language=language, status=status):
                    self.icons._window_result(page.key, status)
                    self.qt.processEvents()
                    self.assertIn(page.i18n.current['icons.window.' + status], page.source.text())
                    self.assertIsNone(self.icons.window_status(self.other))
                    self.assertEqual(0, page.form.horizontalScrollBar().maximum())
                    self.assertEqual(0, page.form.verticalScrollBar().maximum())
            self.icons._window_result(page.key, Issue('launcher', Path('/tmp/a<b.desktop')))
            self.assertIn(page.i18n.current['icons.window.launcher'], page.source.text())
            self.assertIn('a&lt;b.desktop', page.source.toolTip())
            self.icons._window_result(page.key, Issue('alternate', Path('/tmp/.icons/hicolor'),
                                                      '/tmp/a<b (UID 1000, GID 1000, 0775)'))
            self.assertIn(page.i18n.current['icons.window.alternate'], page.source.text())
            self.assertIn(page.i18n.current['icons.window.writable'], page.source.toolTip())
            self.assertIn('/tmp/.icons/hicolor', page.source.toolTip())
            self.assertIn('a&lt;b (UID 1000, GID 1000, 0775)', page.source.toolTip())
            self.icons._window_result(page.key, 'ready')
            self.assertFalse(page.source.toolTip())
            page.cancel.click()

    def test_layout_in_every_language_and_theme(self):
        self.addCleanup(self.qt.setPalette, self.qt.palette())
        self.addCleanup(apply_style_sheet, self.qt, self.qt.styleSheet())
        self.window.resize(820, 550)
        for language in sorted(get_available_keys()):
            self.window.i18n = I18n(*get_locale_keys(language), *get_locale_keys('en'))
            page = self.open()
            self.icons._window_result(page.key, 'ready')
            for theme in WORKSPACE_PALETTES:
                set_theme(theme, self.qt, self.window.logger)
                apply_workspace_style(self.window, theme)
                for index in (0, 1, 2):
                    with self.subTest(language=language, theme=theme, tab=index):
                        page.tabs.setCurrentIndex(index)
                        QTest.qWait(20)
                        self.assertEqual(0, page.form.horizontalScrollBar().maximum())
                        self.assertEqual(0, page.form.verticalScrollBar().maximum())
                        for button in (page.reset, page.cancel, page.save, page.candidate, page.menu):
                            self.assertGreaterEqual(button.width(), button.sizeHint().width())
                        self.assertLess(page.reset.geometry().right(), page.cancel.x())
                        self.assertLess(page.cancel.geometry().right(), page.save.x())
            page.cancel.click()
