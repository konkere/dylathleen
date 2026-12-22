import os
from base64 import b64decode
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from dylathleen.gems.appimage import appdir
from dylathleen.gems.appimage.util import desktop_exec

PNG = b64decode('iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAYAAABytg0kAAAACXBIWXMAAA9hAAAPYQGoP6dp'
                'AAAAFElEQVQImWP8z8Dwn4GBgYGJAQoAHxcCAr7cGDwAAAAASUVORK5CYII=')
SVG = b'<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32"><circle r="20"/></svg>'
DESKTOP = b'[Desktop Entry]\nType=Application\nName=Editor\nExec=demo %f\nIcon=editor\n'


class AppDirTest(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name) / 'AppDir'
        self.root.mkdir()
        self.desktop = self.root / 'demo.desktop'
        self.image = self.root.parent / 'My "$100%" AppImage'

    def file(self, name, data):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def icon(self, name=''):
        return appdir.application_icon(self.root, self.desktop, name)

    def test_root_export_wins_over_helpers_and_ambiguous_bundles_get_direct_launcher(self):
        nested = self.file('usr/share/applications/main.desktop', DESKTOP)
        self.file('usr/lib/helper.desktop', DESKTOP)
        self.assertEqual(nested, appdir.launcher(self.root, 'Demo', self.image).desktop)
        self.desktop.symlink_to(nested.relative_to(self.root))
        self.file('helper.desktop', DESKTOP.replace(b'editor', b'helper'))
        entry = appdir.launcher(self.root, 'Demo', self.image)
        self.assertEqual(self.desktop, entry.desktop)
        self.assertEqual('editor', entry.icon)
        self.assertIn(f'Exec={desktop_exec(self.image)} %f\n', entry.content)
        other = appdir.launcher(self.root, 'Other', self.image)
        self.assertIsNone(other.desktop)
        self.assertEqual('', other.icon)
        self.assertIn(f'Name=Other\nExec={desktop_exec(self.image)}\n', other.content)

    def test_one_usable_entry_among_invalid_exports_is_preserved(self):
        self.desktop.write_bytes(b'broken')
        valid = self.file('main.desktop', DESKTOP)
        os.mkfifo(self.root / 'pipe.desktop')
        entry = appdir.launcher(self.root, 'Demo', self.image)
        self.assertEqual(valid, entry.desktop)
        self.assertEqual('editor', entry.icon)

    def test_invalid_metadata_generates_a_single_safe_name_and_direct_command(self):
        name = 'Пример\\s\r\nExec=other'
        for data in (b'', b'\xff', b'x' * (256 * 1024 + 1), DESKTOP + b'\0',
                     b'[Desktop Entry]\nmalformed', DESKTOP.replace(b'Application', b'Link'),
                     DESKTOP.replace(b'Exec=', b'Other='), DESKTOP.replace(b'Name=', b'Comment='),
                     DESKTOP.replace(b'%f', b'%Z'), DESKTOP.replace(b'%f', b'"broken'),
                     DESKTOP + b'Hidden=true\n', DESKTOP + b'Exec=other\n'):
            with self.subTest(data=data[:60]):
                self.desktop.write_bytes(data)
                entry = appdir.launcher(self.root, name, self.image)
                self.assertIsNone(entry.desktop)
                self.assertEqual(['[Desktop Entry]', 'Type=Application', r'Name=Пример\\s Exec=other',
                                  'Exec=' + desktop_exec(self.image), 'Terminal=false'], entry.content.splitlines())

    def test_command_must_launch_the_image_not_pass_it_to_an_unknown_program(self):
        self.desktop.write_bytes(DESKTOP.replace(b'Exec=demo', b'Exec=missing demo'))
        entry = appdir.launcher(self.root, 'demo', self.image)
        self.assertIsNone(entry.desktop)
        self.assertIn(f'Exec={desktop_exec(self.image)}\n', entry.content)

    def test_desktop_and_icons_cannot_escape_or_block_extraction(self):
        external = self.file('../outside.png', PNG)
        self.desktop.symlink_to(self.file('../outside.desktop', DESKTOP))
        self.assertIsNone(appdir.launcher(self.root, 'Demo', self.image).desktop)
        (self.root / '.DirIcon').symlink_to(external)
        (self.root / 'demo.png').symlink_to(external)
        (self.root / 'loop.svg').symlink_to('loop.svg')
        os.mkfifo(self.root / 'pipe.png')
        for value in ('demo', 'loop', 'pipe', '../outside.png', str(external)):
            with self.subTest(value=value):
                self.assertIsNone(self.icon(value))

    def test_previous_icon_must_be_a_decodable_regular_file_in_the_installation(self):
        external = self.file('../outside.png', PNG)
        link = self.root / 'logo.png'
        link.symlink_to(external)
        pipe = self.root / 'pipe'
        os.mkfifo(pipe)
        for path in (external, link, pipe, self.file('bad.png', b'bad'), self.root / 'missing'):
            with self.subTest(path=path):
                self.assertFalse(appdir.usable_previous_icon(self.root, str(path)))
        self.assertTrue(appdir.usable_previous_icon(self.root, str(self.file('logo.svg', SVG))))

    def test_named_icon_prefers_root_then_hicolor_and_pixmaps_over_unrelated_art(self):
        self.file('aaa.png', PNG)
        self.file('usr/share/icons/hicolor/scalable/actions/main.svg', SVG)
        self.file('usr/share/pixmaps/main.png', PNG)
        vector = self.file('usr/share/icons/hicolor/scalable/apps/main.svg', SVG)
        self.file('usr/share/icons/hicolor/16x16/apps/main.png', PNG)
        export = self.file('main.png', PNG)
        self.assertEqual((PNG, 'png'), self.icon('main'))
        export.unlink()
        self.assertEqual((SVG, 'svg'), self.icon('main'))
        vector.write_bytes(b'broken')
        self.assertEqual((PNG, 'png'), self.icon('main'))
        self.assertIsNone(self.icon('absent'))

    def test_explicit_bundle_paths_and_desktop_escapes(self):
        self.file('usr/share/pixmaps/my icon.svg', SVG)
        for value in ('my icon', r'my\sicon.svg', 'usr/share/pixmaps/my icon.svg', '/usr/share/pixmaps/my icon.svg'):
            with self.subTest(value=value):
                self.assertEqual((SVG, 'svg'), self.icon(value))

    def test_diricon_is_detected_by_content_and_corrupt_files_fall_through(self):
        self.file('bad.svg', b'not an icon')
        self.file('demo.png', PNG)
        path = self.file('.DirIcon', SVG)
        self.assertEqual((SVG, 'svg'), self.icon('bad'))
        path.unlink()
        path.symlink_to('demo.png')
        self.assertEqual((PNG, 'png'), self.icon())
        path.unlink()
        with path.open('wb') as stream:
            stream.truncate(appdir.MAX_LOCAL_BYTES + 1)
        self.assertEqual((PNG, 'png'), self.icon())
