import os
import struct
import zlib
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, get_ident
from unittest import TestCase
from unittest.mock import Mock, patch

import requests
from PyQt5.QtCore import QBuffer, QIODevice, Qt
from PyQt5.QtGui import QColorSpace, QIcon, QImage, QPixmap
from PyQt5.QtTest import QSignalSpy, QTest

from dylathleen.api.abstract.model import PackageStatus
from dylathleen.commons.app_launch import ApplicationLauncher
from dylathleen.commons.desktop_entry import DesktopCatalogue
from dylathleen.commons.icon_choices import IconChoices, icon_key
from dylathleen.commons.icons import _png_for_qt
from dylathleen.gems.appimage.model import AppImage
from dylathleen.gems.bin.icons import ReleaseIcon
from dylathleen.gems.bin.model import BinApplication
from dylathleen.gems.debget.model import DebGetApplication
from dylathleen.gems.flatpak.model import FlatpakApplication
from dylathleen.gems.snap.model import SnapApplication
from dylathleen.gems.snap.snapd import SnapdClient
from dylathleen.view.qt import application_icons
from dylathleen.view.qt.inspector import LaunchIcon
from dylathleen.view.qt.package_table_model import PackageColumn
from dylathleen.view.qt.view_model import PackageView
from dylathleen.view.qt.workspace_style import WORKSPACE_PALETTES, apply_workspace_style
from tests.view.package_window import PackageWindowTest

URL = 'https://example.invalid/icon.png'


def png(color, side=96):
    image = QImage(side, side, QImage.Format_ARGB32)
    image.fill(color)
    buffer = QBuffer()
    buffer.open(QIODevice.WriteOnly)
    image.save(buffer, 'PNG')
    return bytes(buffer.data())


def sized_png(length):
    # Keep private ancillary chunks below libpng's per-chunk allocation limit.
    image = png(Qt.green)
    size, extra = divmod(length - len(image), 16)
    chunks = [image[:-12]]
    for index in range(16):
        data = b'paDd' + bytes(size + (index < extra) - 12)
        chunks.append(struct.pack('>I', len(data) - 4) + data + struct.pack('>I', zlib.crc32(data)))
    return b''.join(chunks) + image[-12:]


def center(pixmap):
    return pixmap.toImage().pixelColor(pixmap.width() // 2, pixmap.height() // 2)


class IconDataTest(TestCase):
    def test_only_the_known_incorrect_profile_is_removed_from_the_reader_copy(self):
        image = QImage.fromData(png(Qt.green))
        image.setColorSpace(QColorSpace(QColorSpace.AdobeRgb))
        buffer = QBuffer()
        buffer.open(QIODevice.WriteOnly)
        self.assertTrue(image.save(buffer, 'PNG'))
        valid = bytes(buffer.data())
        self.assertIn(b'iCCP', valid)
        self.assertEqual(valid, _png_for_qt(valid))
        self.assertEqual(image.colorSpace(), application_icons.decode(valid).colorSpace())

        original = png(Qt.red)
        profile = bytes(3144)

        def insert(data, crc_error=0):
            chunk = b'iCCPTest\0\0' + data
            return (original[:33] + struct.pack('>I', len(chunk) - 4) + chunk
                    + struct.pack('>I', zlib.crc32(chunk) ^ crc_error) + original[33:])

        with patch('dylathleen.commons.icons._INCORRECT_SRGB', sha256(profile).hexdigest()):
            for level in (1, 9):
                source = insert(zlib.compress(profile, level))
                self.assertEqual(original, _png_for_qt(source))
                self.assertEqual(application_icons.decode(original), application_icons.decode(source))
                self.assertIn(b'iCCP', source)
                self.assertIsNone(application_icons.decode(source, limit=len(source) - 1))
            for other in (insert(zlib.compress(profile), 1), insert(b'invalid'), insert(zlib.compress(profile) + b'x'),
                          insert(zlib.compress(bytes(3145))), insert(zlib.compress(b'a' * 3144)), source[:45]):
                self.assertEqual(other, _png_for_qt(other))

    def test_limit_input_dimensions_and_preview_before_display(self):
        self.assertIsNone(application_icons.decode(b'<html>not an image</html>'))
        self.assertIsNone(application_icons.decode(b'x' * (application_icons.MAX_LOCAL_BYTES + 1)))
        self.assertIsNone(application_icons.decode(b'<svg xmlns="http://www.w3.org/2000/svg" width="5000" height="2"/>'))
        self.assertEqual(256, application_icons.decode(png(Qt.red, 512)).width())

    def test_local_png_caprica_size_and_inclusive_limit(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'plexamp.png'
            for size in (4_202_638, 16_777_216, 16_777_217):
                with self.subTest(size=size):
                    content = sized_png(size)
                    self.assertEqual(size, path.write_bytes(content))
                    data = application_icons.read_file(path)
                    if size <= 16_777_216:
                        self.assertEqual(content, data)
                        self.assertEqual(Qt.green, application_icons.decode(data).pixelColor(0, 0))
                    else:
                        self.assertIsNone(data)
                        self.assertIsNone(application_icons.decode(content))
                    self.assertIsNone(application_icons.decode(content, limit=application_icons.MAX_DOWNLOAD_BYTES))

    def test_file_size_and_special_files(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'icon'
            os.mkfifo(path)
            self.assertIsNone(application_icons.read_file(path))
            path.unlink()
            with path.open('wb') as stream:
                stream.truncate(application_icons.MAX_LOCAL_BYTES + 1)
            self.assertIsNone(application_icons.read_file(path))

    def test_http_status_redirect_size_and_cancellation(self):
        with patch('dylathleen.view.qt.application_icons.requests.Session') as factory:
            get = factory.return_value.__enter__.return_value.get
            response = get.return_value.__enter__.return_value
            response.is_redirect = False
            response.headers = {}
            response.status_code = 404
            cancelled = Event()
            self.assertIsNone(application_icons.download(URL, cancelled))
            response.status_code = 200
            response.headers = {'Content-Length': str(application_icons.MAX_DOWNLOAD_BYTES + 1)}
            self.assertIsNone(application_icons.download(URL, cancelled))
            response.iter_content.assert_not_called()
            response.headers = {}
            response.iter_content.return_value = [b'x' * 4_194_304, b'y']
            self.assertIsNone(application_icons.download(URL, cancelled))
            response.iter_content.return_value = [b'a', b'b']
            self.assertEqual(b'ab', application_icons.download(URL, cancelled))
            get.reset_mock()
            response.is_redirect = True
            response.headers = {'Location': 'http://example.invalid/icon'}
            self.assertIsNone(application_icons.download(URL, cancelled))
            get.assert_called_once()
            cancelled.set()
            self.assertIsNone(application_icons.download(URL, cancelled))
            get.assert_called_once()


class IconWindowTest(PackageWindowTest):
    def setUp(self):
        super().setUp()
        self.table = self.window.table_apps
        self.icons = self.table.icons
        self.window.context.internet_checker.offline = False
        self.table.set_download_icons(True)
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.directory = Path(folder.name)

    def row(self, name='Plex', scope='system', installed=True):
        model = FlatpakApplication(id='org.example.' + name, name=name, installed=installed,
                                   installation=scope, branch='stable', arch='x86_64')
        model.icon_url = URL
        model.get_disk_icon_path = Mock(return_value=str(self.directory / scope))
        return PackageView(model, self.window.i18n)

    def settle(self):
        # Local miss -> queued GUI reply -> remote -> queued GUI reply -> optional disk write.
        for pool in (self.icons._files, self.icons._network, self.icons._files):
            self.assertTrue(pool.waitForDone(2000))
            self.qt.processEvents()

    def finish_choices(self):
        self.assertTrue(self.icons._writes.waitForDone(2000))
        self.qt.processEvents()
        self.settle()


class ApplicationIconsTest(IconWindowTest):
    def test_direct_window_status_skips_gtk_publication_but_reset_checks_old_files(self):
        row = self.row()
        key = icon_key(row.model)
        self.table.set_download_icons(False)
        self.table.update_packages([row])
        self.finish_choices()
        with patch.object(application_icons.feedback, 'statuses', return_value={key: 'direct'}) as statuses, \
                patch.object(application_icons.window_icons, 'sync', return_value=None) as sync:
            self.icons.save_choice(row, QImage.fromData(png(Qt.green)), 'theme', 'mine')
            self.finish_choices()
            self.assertEqual('direct', self.icons.window_status(row))
            sync.assert_not_called()
            statuses.return_value = {key: 'dynamic'}
            self.icons.check_windows()
            self.finish_choices()
            self.assertEqual('dynamic', self.icons.window_status(row))
            sync.assert_not_called()
            statuses.return_value = {key: 'deferred'}
            self.icons.reset_choice(row)
            self.finish_choices()
            sync.assert_called_once()
            self.assertEqual('deferred', self.icons.window_status(row))

    def test_only_confirmed_personal_changes_trigger_window_checks(self):
        row = self.row()
        self.table.set_download_icons(False)
        closed = application_icons.feedback.Closed('a' * 64, 'owner')
        with patch.object(application_icons.feedback, 'statuses', side_effect=[{icon_key(row.model): closed},
                                                                             {icon_key(row.model): closed}, {}]), \
                patch.object(application_icons.window_icons, 'sync', side_effect=['waiting', 'ready', None]) as sync:
            self.table.update_packages([row])
            self.icons.inventory([row])
            self.finish_choices()
            preview = self.icons.automatic_preview(row)
            self.settle()
            self.icons.release_preview(preview)
            self.icons.save_choice(row, QImage(), 'theme', 'bad')
            self.finish_choices()
            sync.assert_not_called()
            self.icons.save_choice(row, QImage.fromData(png(Qt.green)), 'theme', 'mine')
            self.finish_choices()
            self.assertEqual('waiting', self.icons.window_status(row))
            self.assertTrue(self.icons._retry.isActive())
            self.icons._retry.timeout.emit()
            self.finish_choices()
            self.assertEqual('ready', self.icons.window_status(row))
            self.icons.reset_choice(row)
            self.finish_choices()
            self.assertIsNone(self.icons.window_status(row))
            self.assertEqual(3, sync.call_count)

    def test_inventory_recovers_previous_selection_off_page_and_checks_neighbours(self):
        row, other = self.row(), self.row(scope='user')
        key = icon_key(row.model)
        choice = self.icons.choices.save(key, QImage.fromData(png(Qt.blue)), 'file', 'gone')
        closed = application_icons.feedback.Closed(choice.digest, 'owner')
        with patch.object(application_icons.feedback, 'statuses', return_value={key: closed}), \
                patch.object(application_icons.window_icons, 'sync', return_value='shared') as sync:
            self.icons.inventory([row, other])
            self.finish_choices()
            sync.assert_called_once()
            self.assertEqual(closed, sync.call_args.kwargs['closed'])
            self.assertIn('plex', sync.call_args.kwargs['neighbours'])
            self.assertEqual('shared', self.icons.window_status(row))
            self.assertIsNone(self.icons.window_status(other))

    def test_automatic_preview_is_read_only_and_never_starts_an_extra_download(self):
        row = self.row()
        path = self.directory / 'system'
        path.write_bytes(png(Qt.green))
        self.table.update_packages([row])
        self.settle()
        self.assertEqual(str(path), self.icons.location(row))
        self.icons.save_choice(row, QImage.fromData(png(Qt.blue)), 'theme', 'player')
        self.finish_choices()
        with (patch.object(application_icons, 'download') as download,
              patch.object(self.window.manager, 'cache_to_disk') as cache):
            preview = self.icons.automatic_preview(row)
            self.settle()
            self.assertEqual(str(path), self.icons.location(preview))
            self.assertEqual(Qt.green, center(self.icons.icon(preview).pixmap(16, 16)))
            self.assertEqual('player', self.icons.location(row))
            self.assertEqual(Qt.blue, center(self.icons.icon(row).pixmap(16, 16)))
            with self.assertRaises(ValueError):
                self.icons.reset_choice(preview)
            self.icons.release_preview(preview)
            self.assertIsNone(self.icons.location(preview))
            path.unlink()
            preview = self.icons.automatic_preview(row)
            self.settle()
            self.assertIs(self.icons.placeholder, self.icons.icon(preview))
            self.icons.release_preview(preview)
            download.assert_not_called()
            cache.assert_not_called()

    def test_choice_replaces_and_resets_only_one_of_two_plex_installations(self):
        inspector = self.full_view()
        self.window.context.internet_checker.offline = True
        self.table.set_download_icons(False)
        self.table.icon_cache.set_expiration(0)
        first, second = self.row(), self.row(scope='user')
        desktop = PackageView(SnapApplication(id='plex', name='plex-desktop', app=True, installed=True,
                                              icon_url='/v2/icons/plex-desktop/icon'), self.window.i18n)
        for scope in ('system', 'user'):
            (self.directory / scope).write_bytes(png(Qt.green))
        original = self.directory / 'chosen.png'
        original.write_bytes(png(Qt.red))

        def verify(index, color):
            label = self.table.indexWidget(self.table.model().index(index, PackageColumn.ICON))
            self.assertEqual(color, center(label.pixmap()))
            self.assertEqual(color, center(inspector.widget().findChild(LaunchIcon).pixmap))

        with (patch.object(SnapdClient, 'icon', return_value=png(Qt.yellow)),
              patch.object(application_icons, 'download') as download,
              patch.object(self.window.manager, 'cache_to_disk') as cache):
            self.table.update_packages([first, second, desktop])
            self.table.selectRow(0)
            self.settle()
            verify(0, Qt.green)
            dimensions = self.table.size(), inspector.geometry()
            self.icons.save_choice(first, QImage(str(original)), 'file', str(original))
            original.unlink()
            self.finish_choices()
            verify(0, Qt.red)
            self.assertEqual(str(original), self.icons.choice(first).location)
            self.assertIsNone(self.icons.choice(second))
            self.icons.save_choice(second, QImage.fromData(png(Qt.blue)), 'theme', 'player')
            self.finish_choices()
            verify(0, Qt.red)
            self.table.selectRow(1)
            verify(1, Qt.blue)
            self.table.selectRow(2)
            verify(2, Qt.yellow)
            self.table.selectRow(0)
            self.icons.save_choice(first, QImage.fromData(png(Qt.magenta)), 'theme', 'new')
            self.finish_choices()
            verify(0, Qt.magenta)
            self.assertEqual(dimensions, (self.table.size(), inspector.geometry()))
            self.icons.reset_choice(first)
            self.finish_choices()
            verify(0, Qt.green)
            self.assertIsNone(self.icons.choice(first))
            self.table.selectRow(1)
            verify(1, Qt.blue)
            self.assertEqual(png(Qt.green), (self.directory / 'system').read_bytes())
            download.assert_not_called()
            cache.assert_not_called()

    def test_choice_before_automatic_sources_and_corrupt_copy_falls_back(self):
        pkg, _ = self.desktop_package(Qt.blue)
        pkg.architecture = 'amd64'
        entry = dict(url='https://github.com/user/repo', version='v1')
        tool = BinApplication('/usr/bin/editor', entry, True, self.window.i18n)
        snap = SnapApplication(name='player', id='player', installed=True, app=True, rev='42',
                               icon_url='/v2/icons/player/icon')
        app = AppImage(name='Editor', installed=True, install_id='tool', url_icon=URL)
        rows = [PackageView(model, self.window.i18n) for model in (app, tool, snap, pkg)] + [self.row()]
        with (patch('dylathleen.gems.bin.icons.CACHE_DIR', str(self.directory)),
              patch.object(ReleaseIcon, 'download') as fetch,
              patch.object(SnapdClient, 'icon') as socket,
              patch.object(application_icons, 'download', return_value=png(Qt.blue)) as download):
            for row in rows:
                IconChoices().save(icon_key(row.model), QImage.fromData(png(Qt.red)), 'theme', 'test')
            self.table.update_packages(rows)
            self.settle()
            for row in rows:
                self.assertEqual(Qt.red, center(self.icons.icon(row).pixmap(16)))
            fetch.assert_not_called()
            socket.assert_not_called()
            download.assert_not_called()
            self.assertIsNone(self.table.icon_cache.get(URL))
            app.version = '2'
            app.install_dir = '/moved'
            self.table.update_package(rows[0])
            self.settle()
            choice = self.icons.choice(rows[0])
            self.assertIsNotNone(choice)
            (self.icons.choices.directory / choice.filename).write_bytes(b'changed')
            self.table.update_package(rows[0])
            self.settle()
            self.assertIsNone(self.icons.choice(rows[0]))
            self.assertEqual(Qt.blue, center(self.icons.icon(rows[0]).pixmap(16)))
            download.assert_called_once()

    def test_pending_shared_download_cannot_overwrite_a_new_choice(self):
        rows = [PackageView(AppImage(name='Player', installed=True, install_id=key, url_icon=URL),
                            self.window.i18n) for key in ('one', 'two')]
        gate, entered = Event(), Event()

        def delayed(url, cancelled):
            entered.set()
            gate.wait(5)
            return png(Qt.red)

        with patch.object(application_icons, 'download', side_effect=delayed) as download:
            try:
                self.table.update_packages(rows)
                self.assertTrue(self.icons._files.waitForDone(2000))
                self.qt.processEvents()
                self.assertTrue(entered.wait(2))
                self.icons.save_choice(rows[0], QImage.fromData(png(Qt.green)), 'theme', 'mine')
                self.assertTrue(self.icons._writes.waitForDone(2000))
                self.qt.processEvents()
                self.assertTrue(self.icons._files.waitForDone(2000))
                self.qt.processEvents()
                self.assertEqual(Qt.green, center(self.icons.icon(rows[0]).pixmap(16)))
            finally:
                gate.set()
            self.settle()
            self.assertEqual(Qt.green, center(self.icons.icon(rows[0]).pixmap(16)))
            self.assertEqual(Qt.red, center(self.icons.icon(rows[1]).pixmap(16)))
            self.icons.reset_choice(rows[0])
            self.finish_choices()
            self.assertEqual(Qt.red, center(self.icons.icon(rows[0]).pixmap(16)))
            download.assert_called_once()

    def test_choice_survives_page_change_and_failed_save_preserves_current_result(self):
        self.window.context.internet_checker.offline = True
        row = self.row()
        self.table.update_packages([row])
        done = QSignalSpy(self.icons.choice_finished)
        self.icons.save_choice(row, QImage.fromData(png(Qt.red)), 'theme', 'player')
        self.table.update_packages([])
        self.finish_choices()
        self.assertIsNone(done[0][1])
        with self.assertRaises(ValueError):
            self.icons.reset_choice(row)
        row = self.row()
        row.model.commit = 'b' * 64
        self.table.update_packages([row])
        self.settle()
        self.assertEqual(Qt.red, center(self.icons.icon(row).pixmap(16)))
        self.icons.save_choice(row, QImage(), 'theme', 'invalid')
        self.finish_choices()
        self.assertIsInstance(done[1][1], ValueError)
        self.assertEqual(Qt.red, center(self.icons.icon(row).pixmap(16)))
        row.model.installation = 'user'
        with self.assertRaises(ValueError):
            self.icons.reset_choice(row)

    def test_reset_discards_queued_personal_icon_and_keeps_write_order(self):
        row = self.row()
        (self.directory / 'system').write_bytes(png(Qt.green))
        self.table.update_packages([row])
        self.settle()
        done = QSignalSpy(self.icons.choice_finished)
        self.icons.save_choice(row, QImage.fromData(png(Qt.red)), 'theme', 'first')
        self.icons.save_choice(row, QImage.fromData(png(Qt.blue)), 'theme', 'second')
        self.icons.reset_choice(row)
        self.finish_choices()
        self.assertEqual(3, len(done))
        self.assertIsNone(self.icons.choice(row))
        self.assertEqual(Qt.green, center(self.icons.icon(row).pixmap(16)))
        self.assertEqual((None, None), IconChoices().load(icon_key(row.model)))

    def test_one_result_for_row_and_inspector_with_zero_ttl(self):
        self.table.icon_cache.set_expiration(0)
        inspector = self.full_view()
        # Let the window manager constrain the initial size before measuring the icon load.
        self.wait_for_table_layout()
        row = self.row()
        content = png(Qt.green)
        with (patch.object(application_icons, 'download', return_value=content) as download,
              patch.object(self.window.manager, 'cache_to_disk') as save):
            self.table.update_packages([row])
            self.table.selectRow(0)
            geometry = self.table.size(), inspector.geometry()
            self.settle()
            label = self.table.indexWidget(self.table.model().index(0, PackageColumn.ICON))
            self.assertEqual(Qt.green, center(label.pixmap()))
            self.assertEqual(Qt.green, center(inspector.widget().findChild(LaunchIcon).pixmap))
            inspector.render(force=True)
            self.assertEqual(Qt.green, center(inspector.widget().findChild(LaunchIcon).pixmap))
            self.assertEqual(geometry, (self.table.size(), inspector.geometry()))
            self.assertIsNone(self.table.icon_cache.get(URL))
            download.assert_called_once()
            save.assert_called_once()
            self.assertEqual(content, save.call_args.kwargs['icon_bytes'])

    def test_offline_flatpak_warm_cache_cold_svg_and_broken_candidates(self):
        self.window.context.internet_checker.offline = True
        self.table.set_download_icons(False)
        models = [FlatpakApplication(id='com.plexamp.Plexamp', name='Plexamp', installed=True, installation=scope,
                                     branch=branch, origin='flathub', arch='x86_64', commit='a' * 12)
                  for scope, branch in (('system', 'stable'), ('user', 'stable'), ('user', 'beta'))]
        rows = [PackageView(model, self.window.i18n) for model in models]
        with (patch('dylathleen.api.abstract.model.CACHE_DIR', str(self.directory)),
              patch.dict(os.environ, FLATPAK_SYSTEM_DIR=str(self.directory / 'system'),
                         FLATPAK_USER_DIR=str(self.directory / 'user')),
              patch.object(application_icons, 'download') as download):
            legacy = self.directory / 'flatpak/installed/com.plexamp.Plexamp/icon.png'
            legacy.parent.mkdir(parents=True)
            legacy.write_bytes(png(Qt.yellow))
            warm = Path(models[0].get_disk_icon_path())
            warm.parent.mkdir(parents=True)
            warm.write_bytes(png(Qt.red))
            for model in models:
                model.icon_url = URL
                branch = self.directory / model.installation / 'app' / model.id / model.arch / model.branch
                active = branch / ('a' * 64)
                active.mkdir(parents=True)
                (branch / 'active').symlink_to(active)
                svg = active / 'export/share/icons/hicolor/scalable/apps/com.plexamp.Plexamp.svg'
                svg.parent.mkdir(parents=True)
                svg.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32">'
                               '<rect width="32" height="32" fill="#0000ff"/></svg>')
            svg.write_bytes(b'broken')
            fallback = active / 'files/share/app-info/icons/flatpak/128x128/com.plexamp.Plexamp.png'
            fallback.parent.mkdir(parents=True)
            fallback.write_bytes(png(Qt.green))
            self.table.update_packages(rows)
            self.settle()
            for row, color in zip(rows, (Qt.red, Qt.blue, Qt.green)):
                self.assertEqual(color, center(self.table.application_icon(row).pixmap(16)))
            self.assertIsNone(self.table.icon_cache.get(URL))
            download.assert_not_called()

    def test_offline_snap_instances_prefer_socket_then_local_file_over_store_cache(self):
        self.window.context.internet_checker.offline = True
        self.table.set_download_icons(False)
        rows = [PackageView(SnapApplication(name=name, id='same-store-id', app=True, installed=True, rev='42',
                                            icon_url=f'/v2/icons/{name}/icon'), self.window.i18n)
                for name in ('player', 'player_work')]
        threads = []

        def icon(instance, limit, cancelled):
            threads.append(get_ident())
            return png(Qt.red) if instance == 'player' else b'<html/>'

        with (patch('dylathleen.api.abstract.model.CACHE_DIR', str(self.directory)),
              patch('dylathleen.gems.snap.snap.SNAP_MOUNTS', (self.directory,)),
              patch.object(SnapdClient, 'icon', side_effect=icon) as socket,
              patch.object(application_icons, 'download') as download):
            active = self.directory / 'player_work/42'
            logo = active / 'meta/gui/icon.png'
            logo.parent.mkdir(parents=True)
            logo.write_bytes(png(Qt.blue))
            (active.parent / 'current').symlink_to(active)
            for row in rows:
                path = Path(row.model.get_disk_icon_path())
                path.parent.mkdir(parents=True)
                path.write_bytes(png(Qt.yellow))
            self.table.update_packages(rows)
            self.settle()
            for row, color in zip(rows, (Qt.red, Qt.blue)):
                self.assertEqual(color, center(self.table.application_icon(row).pixmap(16)))
            self.assertNotIn(get_ident(), threads)
            self.assertEqual(2, socket.call_count)
            download.assert_not_called()
            self.table.update_package(rows[0])
            self.assertTrue(self.icons._files.waitForDone(2000))
            rows[0].model.rev = '43'
            ready = QSignalSpy(self.icons.changed)
            self.qt.processEvents()
            self.assertEqual(0, len(ready))

    def desktop_package(self, color):
        binary = self.directory / 'tool'
        binary.touch(mode=0o755)
        desktop = binary.with_suffix('.desktop')
        logo = binary.with_suffix('.png')
        logo.write_bytes(png(color))
        desktop.write_text(f'[Desktop Entry]\nType=Application\nName=Tool\nExec={binary}\nIcon={logo}\n')
        pkg = DebGetApplication('sunflower', None, ('1', 'installed'), 'github', None, {})
        ApplicationLauncher(self.window.i18n).populate(pkg, DesktopCatalogue(()), {}, files=[str(binary), str(desktop)])
        return pkg, binary

    def test_bound_desktop_supplies_table_and_inspector_before_repository(self):
        inspector = self.full_view()
        pkg, binary = self.desktop_package(Qt.blue)
        tool = BinApplication(str(binary), dict(url='https://github.com/user/repo', version='v1'),
                              False, self.window.i18n)
        ApplicationLauncher(self.window.i18n).populate(tool, DesktopCatalogue(()), {}, managed_path=str(binary))
        with (patch('dylathleen.gems.bin.icons.CACHE_DIR', str(self.directory)),
              patch.object(ReleaseIcon, 'download') as fetch):
            for model in (pkg, tool):
                row = PackageView(model, self.window.i18n)
                self.table.update_packages([row])
                self.table.selectRow(0)
                self.settle()
                self.assertEqual(Qt.blue, center(self.table.application_icon(row).pixmap(16)))
                self.assertEqual(Qt.blue, center(inspector.widget().findChild(LaunchIcon).pixmap))
            fetch.assert_not_called()

    def test_bin_release_cache_offline_gates_and_late_update(self):
        entry = dict(url='https://github.com/user/repo', version='v1', hash='one')
        model = BinApplication('/usr/bin/tool', entry, True, self.window.i18n)
        row = PackageView(model, self.window.i18n)
        self.table.icon_cache.set_expiration(0)
        with (patch('dylathleen.gems.bin.icons.CACHE_DIR', str(self.directory)),
              patch.object(ReleaseIcon, 'download', return_value=png(Qt.red)) as fetch,
              patch.object(self.window.manager, 'cache_to_disk') as save):
            self.table.set_download_icons(False)
            self.table.update_packages([row])
            self.settle()
            self.window.context.internet_checker.offline = True
            self.table.set_download_icons(True)
            self.settle()
            fetch.assert_not_called()
            self.window.context.internet_checker.offline = False
            self.table.update_package(row)
            self.settle()
            self.assertEqual(Qt.red, center(self.table.application_icon(row).pixmap(16)))
            self.window.context.internet_checker.offline = True
            self.table.update_packages([row])
            self.settle()
            self.assertEqual(Qt.red, center(self.table.application_icon(row).pixmap(16)))
            fetch.assert_called_once()
            save.assert_not_called()
            entry['hash'] = 'two'
            self.window.context.internet_checker.offline = False
            self.table.update_package(row)
            self.assertTrue(self.icons._files.waitForDone(2000))
            self.qt.processEvents()
            self.assertTrue(self.icons._network.waitForDone(2000))
            entry['hash'] = 'three'
            self.qt.processEvents()
            self.assertIs(self.table.placeholder_icon, self.table.application_icon(row))
            self.assertFalse(model.get_icon_repository().path.exists())
            fetch.return_value = b'broken'
            self.table.update_package(row)
            self.settle()
            self.assertFalse(model.get_icon_repository().path.exists())
            self.assertTrue(model.get_icon_repository().path.with_suffix('.error').exists())

    def test_disk_precedes_url_cache_and_cannot_poison_other_rows(self):
        first, second = self.row(), self.row(scope='user')
        (self.directory / 'system').write_bytes(png(Qt.red))
        (self.directory / 'user').write_bytes(b'broken')
        pixmap = QPixmap(32, 32)
        pixmap.fill(Qt.blue)
        self.table.icon_cache.add(URL, {'icon': QIcon(pixmap), 'bytes': None})
        with patch.object(application_icons, 'download') as download:
            self.table.update_packages([first, second])
            self.settle()
            self.assertEqual(Qt.red, center(self.table.application_icon(first).pixmap(16)))
            self.assertEqual(Qt.blue, center(self.table.application_icon(second).pixmap(16)))
            self.assertEqual(Qt.blue, center(self.table.icon_cache.get(URL)['icon'].pixmap(16)))
            download.assert_not_called()

    def test_invalid_disk_falls_through_to_download_without_overwriting_existing_file(self):
        path = self.directory / 'system'
        path.write_bytes(b'not a PNG')
        row = self.row()
        with (patch.object(application_icons, 'download', return_value=png(Qt.green)),
              patch.object(self.window.manager, 'cache_to_disk') as save):
            self.table.update_packages([row])
            self.settle()
            self.assertEqual(Qt.green, center(self.table.application_icon(row).pixmap(16)))
            save.assert_not_called()
            self.assertEqual(b'not a PNG', path.read_bytes())

    def test_unavailable_theme_falls_back_and_valid_theme_skips_network(self):
        row = self.row()
        row.model.get_disk_icon_path.return_value = 'theme-example'
        pixmap = QPixmap(32, 32)
        pixmap.fill(Qt.red)
        with (patch.object(QIcon, 'fromTheme', side_effect=[QIcon(pixmap), QIcon()]),
              patch.object(application_icons, 'download', return_value=png(Qt.green)) as download):
            self.table.update_packages([row])
            self.settle()
            self.assertEqual(Qt.red, center(self.table.application_icon(row).pixmap(16)))
            download.assert_not_called()
            self.table.update_package(row)
            self.settle()
            self.assertEqual(Qt.green, center(self.table.application_icon(row).pixmap(16)))

    def test_offline_disabled_loading_and_local_api_paths_never_start_http(self):
        row = self.row(installed=False)
        self.table.set_download_icons(False)
        with patch.object(application_icons, 'download') as download:
            self.table.update_packages([row])
            self.window.context.internet_checker.offline = True
            self.table.set_download_icons(True)
            self.settle()
            self.assertIs(self.table.placeholder_icon, self.table.application_icon(row))
            self.window.context.internet_checker.offline = False
            row.model.status = PackageStatus.LOADING_DATA
            self.table.set_download_icons(False)
            self.table.set_download_icons(True)
            self.settle()
            row.model.status = PackageStatus.READY
            row.model.icon_url = '/v2/icons/example/icon'
            self.table.update_package(row)
            self.settle()
            download.assert_not_called()

    def test_shared_download_and_warm_cache_do_not_repeat_http(self):
        rows = [self.row(name, installed=False) for name in ('First', 'Second')]
        with patch.object(application_icons, 'download', return_value=png(Qt.green)) as download:
            for _ in range(2):
                self.table.update_packages(rows)
                self.settle()
                for row in rows:
                    self.assertEqual(Qt.green, center(self.table.application_icon(row).pixmap(16)))
            download.assert_called_once()

    def test_warm_url_populates_each_installed_cache_for_offline_reopen(self):
        content = png(Qt.green)
        with (patch('dylathleen.api.abstract.model.CACHE_DIR', str(self.directory)),
              patch.object(application_icons, 'download', return_value=content) as download,
              patch.object(self.window.manager, 'cache_to_disk', self.window.manager.serialize_to_disk)):
            rows = []
            for scope in ('system', 'user'):
                model = FlatpakApplication(id='org.example.Player', name='Player', installed=True,
                                           installation=scope, branch='stable', arch='x86_64')
                model.icon_url = URL
                self.assertTrue(Path(model.get_disk_icon_path()).is_relative_to(self.directory))
                row = PackageView(model, self.window.i18n)
                rows.append(row)
                self.table.update_packages([row])
                self.settle()
                self.assertEqual(Qt.green, center(self.table.application_icon(row).pixmap(16)))
            download.assert_called_once()
            self.assertNotEqual(rows[0].model.get_disk_icon_path(), rows[1].model.get_disk_icon_path())
            self.table.icon_cache.set_expiration(0)
            self.window.context.internet_checker.offline = True
            self.table.update_packages(rows)
            self.settle()
            for row in rows:
                self.assertEqual(Qt.green, center(self.table.application_icon(row).pixmap(16)))

    def test_mixed_page_without_internet_or_without_downloads(self):
        inspector = self.full_view()
        self.table.icon_cache.set_expiration(0)
        flatpak = self.row()
        (self.directory / 'system').write_bytes(png(Qt.red))
        snap = SnapApplication(name='player', id='player', installed=True, app=True, rev='42',
                               icon_url='/v2/icons/player/icon')
        app_logo = self.directory / 'logo.png'
        app_logo.write_bytes(png(Qt.blue))
        app = AppImage(name='Editor', installed=True, icon_path=str(app_logo), url_icon=URL)
        pkg, _ = self.desktop_package(Qt.yellow)
        entry = dict(url='https://github.com/user/repo', version='v1', hash='one')
        tool = BinApplication('/usr/bin/editor', entry, True, self.window.i18n)
        missing = BinApplication('/usr/bin/other', dict(entry, hash='two'), True, self.window.i18n)
        rows = [flatpak] + [PackageView(model, self.window.i18n) for model in (snap, app, pkg, tool, missing)]
        rows.append(self.row('Missing', installed=False))
        with (patch('dylathleen.api.abstract.model.CACHE_DIR', str(self.directory)),
              patch('dylathleen.gems.bin.icons.CACHE_DIR', str(self.directory)),
              patch.object(SnapdClient, 'icon', return_value=png(Qt.green)),
              patch.object(ReleaseIcon, 'download') as fetch,
              patch.object(application_icons, 'download') as download):
            tool.get_icon_repository().store(png(Qt.magenta))
            for offline, downloads in ((True, True), (False, False)):
                self.window.context.internet_checker.offline = offline
                self.table.set_download_icons(downloads)
                self.table.update_packages(rows)
                self.settle()
                for index, color in enumerate((Qt.red, Qt.green, Qt.blue, Qt.yellow, Qt.magenta)):
                    self.table.selectRow(index)
                    label = self.table.indexWidget(self.table.model().index(index, PackageColumn.ICON))
                    self.assertEqual(color, center(label.pixmap()))
                    self.assertEqual(color, center(inspector.widget().findChild(LaunchIcon).pixmap))
                for row in rows[-2:]:
                    self.assertIs(self.table.placeholder_icon, self.table.application_icon(row))
                download.assert_not_called()
                fetch.assert_not_called()

    def test_navigation_during_download_then_warm_return_and_reselection(self):
        inspector = self.full_view()
        self.window.display_limit = 1
        models = [AppImage(name=name, installed=True, install_id=name, url_icon=URL + '?' + name,
                           i18n=self.window.i18n) for name in ('Alpha', 'Beta')]
        started, release = Event(), Event()
        red, blue = png(Qt.red), png(Qt.blue)

        def delayed(url, cancelled):
            if url == models[0].icon_url:
                started.set()
                release.wait(5)
                return red
            return blue

        with patch.object(application_icons, 'download', side_effect=delayed) as download:
            try:
                self.window.update_pkgs(models, as_installed=True)
                self.assertTrue(self.icons._files.waitForDone(2000))
                self.qt.processEvents()
                self.assertTrue(started.wait(2))
                self.window.next_page.click()
                self.table.selectRow(0)
                for theme in WORKSPACE_PALETTES:
                    apply_workspace_style(self.window, theme)
                self.filter_name('beta')
            finally:
                release.set()
            self.settle()
            self.assertIsNone(self.table.icon_cache.get(models[0].icon_url))
            self.assertEqual(Qt.blue, center(inspector.widget().findChild(LaunchIcon).pixmap))
            self.filter_name('')
            self.settle()
            self.table.selectRow(0)
            self.assertEqual(Qt.red, center(inspector.widget().findChild(LaunchIcon).pixmap))
            count = download.call_count
            for button, color in ((self.window.next_page, Qt.blue), (self.window.previous_page, Qt.red)):
                button.click()
                self.table.selectRow(0)
                self.settle()
                self.assertEqual(color, center(inspector.widget().findChild(LaunchIcon).pixmap))
            self.assertEqual(count, download.call_count)

    def test_large_list_only_downloads_visited_pages_once(self):
        self.full_view()
        self.window.display_limit = 20
        models = [AppImage(name=f'App {n:04d}', installed=True, install_id=f'app-{n}', url_icon=f'{URL}?{n}',
                           i18n=self.window.i18n) for n in range(2000)]
        with patch.object(application_icons, 'download', return_value=png(Qt.green)) as download:
            self.window.update_pkgs(models, as_installed=True)
            for button, expected in ((None, 20), (self.window.next_page, 40), (self.window.previous_page, 40)):
                if button:
                    button.click()
                self.settle()
                self.assertEqual(20, self.table.model().rowCount())
                bar = self.table.verticalScrollBar()
                self.assertGreater(bar.maximum(), 0)
                for index in (19, 0):
                    self.table.selectRow(index)
                    self.qt.processEvents()
                    label = self.table.indexWidget(self.table.model().index(index, PackageColumn.ICON))
                    self.assertEqual(Qt.green, center(label.pixmap()))
                self.assertEqual(expected, download.call_count)
            self.assertEqual(40, len({call.args[0] for call in download.call_args_list}))

    def test_bad_cache_entry_and_cancelled_refresh_with_the_same_row(self):
        row = self.row(installed=False)
        self.table.icon_cache.add(URL, {'icon': QIcon(), 'bytes': b'broken'})
        with patch.object(application_icons, 'download', side_effect=[png(Qt.red), png(Qt.green)]):
            self.table.update_packages([row])
            self.assertTrue(self.icons._network.waitForDone(2000))
            # Reuse the exact row and source before the first completion reaches the GUI.
            self.table.update_packages([row])
            ready = QSignalSpy(self.icons.changed)
            self.settle()
            self.assertEqual(1, len(ready))
            self.assertEqual(Qt.green, center(self.table.application_icon(row).pixmap(16)))
            self.assertEqual(Qt.green, center(self.table.icon_cache.get(URL)['icon'].pixmap(16)))
            self.table.stop_file_downloader()
            self.assertEqual(Qt.green, center(self.table.application_icon(row).pixmap(16)))

    def test_invalid_image_and_timeout_do_not_enter_cache(self):
        row = self.row(installed=False)
        with patch.object(application_icons, 'download', side_effect=[b'<html/>', requests.Timeout()]):
            for _ in range(2):
                self.table.update_packages([row])
                self.settle()
                self.assertIs(self.table.placeholder_icon, self.table.application_icon(row))
                self.assertIsNone(self.table.icon_cache.get(URL))

    def test_queued_reply_rechecks_model_identity_source_and_generation(self):
        with patch.object(application_icons, 'download', return_value=png(Qt.red)):
            for change in ('scope', 'model', 'url', 'reset', 'disabled'):
                with self.subTest(change=change):
                    row = self.row(installed=False)
                    self.table.update_packages([row])
                    self.assertTrue(self.icons._network.waitForDone(2000))
                    ready = QSignalSpy(self.icons.changed)
                    if change == 'scope':
                        row.model.installation = 'user'
                    elif change == 'model':
                        row.update_model(self.row(installed=False).model)
                    elif change == 'url':
                        row.model.icon_url = URL + '?v=2'
                    elif change == 'reset':
                        self.table.update_packages([])
                    else:
                        self.table.set_download_icons(False)
                    self.qt.processEvents()
                    self.assertEqual(0, len(ready))
                    self.assertIsNone(self.table.icon_cache.get(URL))
                    self.assertIs(self.table.placeholder_icon, self.table.application_icon(row))

    def test_slow_download_does_not_block_local_decode_or_the_gui(self):
        gate, entered = Event(), Event()
        worker_threads = []
        original_decode = application_icons.decode

        def slow_download(url, cancelled):
            entered.set()
            gate.wait(3)
            return png(Qt.red)

        def decode(content, **kwargs):
            worker_threads.append(get_ident())
            return original_decode(content, **kwargs)

        path = self.directory / 'logo.png'
        path.write_bytes(png(Qt.blue))
        local = PackageView(AppImage(name='Local', installed=True, icon_path=str(path)), self.window.i18n)
        remote = self.row(installed=False)
        with (patch.object(application_icons, 'decode', side_effect=decode),
              patch.object(application_icons, 'download', side_effect=slow_download)):
            try:
                self.table.update_packages([remote, local])
                self.assertTrue(entered.wait(1))
                self.assertTrue(self.icons._files.waitForDone(2000))
                QTest.qWait(20)
                self.assertEqual(Qt.blue, center(self.table.application_icon(local).pixmap(16)))
                self.assertIs(self.table.placeholder_icon, self.table.application_icon(remote))
            finally:
                gate.set()
            self.settle()
            self.assertEqual(Qt.red, center(self.table.application_icon(remote).pixmap(16)))
            self.assertEqual(2, len(worker_threads))
            self.assertNotIn(get_ident(), worker_threads)
