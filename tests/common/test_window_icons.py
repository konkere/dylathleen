import errno
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QImage

from dylathleen.commons import menu_files
from dylathleen.commons.icon_choices import IconChoices
from dylathleen.commons.menu_entries import MenuError
from dylathleen.commons.window_files import Overrides, folder, theme
from tests.common.test_icon_choices import image


class WindowFilesTest(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        env = patch.dict(os.environ, HOME=temp.name, XDG_DATA_HOME=str(self.root / 'data'))
        env.start()
        self.addCleanup(env.stop)
        self.store = IconChoices()
        context = self.store._directory(create=True, write=True)
        self.fd = context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)
        self.files = Overrides(self.fd, 'key')
        self.path = folder('16') / 'Demo.png'
        self.large = folder('32') / self.path.name

    def publish(self, color=Qt.red):
        self.files.publish('Demo', 'binding', str(color), image(color))

    def test_publish_replace_restart_and_reset(self):
        self.publish()
        for size in (16, 32):
            path = folder(str(size)) / self.path.name
            self.assertEqual(size, QImage(str(path)).width())
            self.assertEqual(Qt.red, QImage(str(path)).pixelColor(0, 0))
        self.files = Overrides(self.fd, 'key')
        self.publish(Qt.green)
        self.assertEqual(Qt.green, QImage(str(self.path)).pixelColor(0, 0))
        with self.assertRaises(MenuError):
            Overrides(self.fd, 'other').publish('Demo', 'binding', 'other', image())
        Overrides(self.fd, 'key').withdraw()
        self.assertFalse(self.path.exists() or self.large.exists())

    def test_edited_or_replaced_file_survives_even_if_identical(self):
        self.publish()
        replacement = self.root / 'foreign'
        replacement.write_bytes(self.path.read_bytes())
        replacement.replace(self.path)
        self.large.write_bytes(b'changed')
        with self.assertRaises(MenuError):
            self.publish(Qt.blue)
        with self.assertRaises(MenuError):
            self.files.withdraw()
        self.assertTrue(self.path.exists())
        self.assertEqual(b'changed', self.large.read_bytes())

    def test_symlink_and_hardlink_cannot_redirect_changes(self):
        theme().parent.mkdir()
        theme().symlink_to(self.root)
        with self.assertRaises(OSError):
            self.publish()
        self.assertFalse((self.root / '16x16').exists())
        theme().unlink()
        self.publish()
        os.link(self.path, self.root / 'other')
        self.large.unlink()
        self.large.symlink_to(self.root / 'missing')
        with self.assertRaises(MenuError):
            self.files.withdraw()
        self.assertTrue(self.large.is_symlink() and self.path.exists())

    def test_xattr_required_before_publication(self):
        with patch('os.setxattr', side_effect=OSError(errno.ENOTSUP, 'unsupported')):
            with self.assertRaises(OSError):
                self.publish()
        self.assertFalse(self.path.exists())

    def test_recover_before_and_after_atomic_switch(self):
        self.publish()
        with patch.object(menu_files, '_rename', side_effect=OSError()):
            with self.assertRaises(OSError):
                self.publish(Qt.blue)
        self.files = Overrides(self.fd, 'key')
        self.assertEqual(Qt.red, QImage(str(self.path)).pixelColor(0, 0))
        with patch.object(self.files, '_recover', side_effect=OSError()):
            with self.assertRaises(OSError):
                self.publish(Qt.blue)
        self.files = Overrides(self.fd, 'key')
        self.assertEqual(Qt.blue, QImage(str(self.path)).pixelColor(0, 0))
        self.files.withdraw()
        self.assertFalse(self.path.exists() or self.large.exists())

    def test_interrupted_switch_followed_by_foreign_edit(self):
        with patch.object(self.files, '_recover', side_effect=OSError()):
            with self.assertRaises(OSError):
                self.publish()
        self.path.write_bytes(b'foreign')
        with self.assertRaises(MenuError):
            Overrides(self.fd, 'key')
        self.assertEqual(b'foreign', self.path.read_bytes())
