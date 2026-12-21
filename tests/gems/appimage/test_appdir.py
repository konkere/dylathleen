import os
from base64 import b64decode
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from dylathleen.gems.appimage import appdir

PNG = b64decode('iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAYAAABytg0kAAAACXBIWXMAAA9hAAAPYQGoP6dp'
                'AAAAFElEQVQImWP8z8Dwn4GBgYGJAQoAHxcCAr7cGDwAAAAASUVORK5CYII=')
SVG = b'<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32"><circle r="20"/></svg>'


class AppDirTest(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name) / 'AppDir'
        self.root.mkdir()
        self.desktop = self.root / 'demo.desktop'

    def file(self, name, data):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def icon(self, name=''):
        return appdir.application_icon(self.root, self.desktop, name)

    def test_root_export_wins_over_helpers_and_ambiguous_bundles_are_rejected(self):
        nested = self.file('usr/share/applications/main.desktop', b'')
        self.file('usr/lib/helper.desktop', b'')
        self.assertEqual(nested, appdir.desktop_file(self.root, 'Demo'))
        self.desktop.symlink_to(nested.relative_to(self.root))
        self.file('helper.desktop', b'')
        self.assertEqual(self.desktop, appdir.desktop_file(self.root, 'Demo'))
        with self.assertRaises(ValueError):
            appdir.desktop_file(self.root, 'Other')

    def test_desktop_and_icons_cannot_escape_or_block_extraction(self):
        external = self.file('../outside.png', PNG)
        self.desktop.symlink_to(external)
        with self.assertRaises(ValueError):
            appdir.desktop_file(self.root, 'Demo')
        (self.root / '.DirIcon').symlink_to(external)
        (self.root / 'demo.png').symlink_to(external)
        (self.root / 'loop.svg').symlink_to('loop.svg')
        os.mkfifo(self.root / 'pipe.png')
        for value in ('demo', 'loop', 'pipe', '../outside.png', str(external)):
            with self.subTest(value=value):
                self.assertIsNone(self.icon(value))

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
