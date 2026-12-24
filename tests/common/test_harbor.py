import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from dylathleen.commons import harbor, harbor_move
from dylathleen.commons.icon_choices import IconChoices
from dylathleen.commons.menu_entries import MenuError
from dylathleen.commons.window_files import Overrides, journal
from dylathleen.view.core.config import CoreConfigManager
from tests.common import test_menu_icons
from tests.common.test_icon_choices import image


class HarborTest(TestCase):
    def setUp(self):
        with patch.object(test_menu_icons, 'TemporaryDirectory', lambda: TemporaryDirectory(dir='/tmp')):
            test_menu_icons.MenuTest.setUp(self)
        self.default = self.root / '.dylathleen'
        self.new = self.root / 'Новая папка'
        self.config = self.root / '.config/dylathleen/config.yml'
        setting = patch('dylathleen.view.core.config.FILE_PATH', str(self.config))
        setting.start()
        self.addCleanup(setting.stop)
        self.manager = CoreConfigManager()
        self.pending = self.config.parent / harbor.JOURNAL

    def move(self):
        return harbor_move.save(self.manager, self.manager.get_config(), self.default, str(self.new))

    @staticmethod
    def existing_icons(root):
        root.mkdir(mode=0o700, exist_ok=True)
        icons = root / 'icons'
        icons.mkdir(mode=0o700, exist_ok=True)
        return icons

    def test_empty_home_is_never_removed_even_with_a_receipt(self):
        with TemporaryDirectory() as home, patch.dict(os.environ, HOME=home):
            path = Path(home)
            fd = os.open(path, os.O_DIRECTORY)
            parent = os.open(path.parent, os.O_DIRECTORY)
            try:
                harbor.mark_created(path, fd)
                with patch('os.rmdir') as remove:
                    self.assertFalse(harbor.remove_empty(path, fd, parent))
                    remove.assert_not_called()
            finally:
                os.close(parent)
                os.close(fd)
            self.assertTrue(path.is_dir())

    def test_preexisting_directories_are_never_claimed(self):
        original = self.existing_icons(self.default)
        self.store.save('demo', image(), 'file', 'old')
        self.assertIsNone(self.move())
        self.assertEqual([], os.listdir(original))

    def test_report_other_files_beside_preexisting_icons_directory(self):
        original = self.existing_icons(self.default)
        other = self.default / '.private'
        other.write_bytes(b'mine')
        self.store.save('demo', image(), 'file', 'old')
        self.assertEqual(self.default, self.move())
        self.assertEqual(b'mine', other.read_bytes())
        self.assertEqual([], os.listdir(original))

    def test_keep_nonempty_root_and_report_path(self):
        self.store.save('demo', image(), 'file', 'old')
        other = self.default / '.private'
        other.mkdir()
        self.assertEqual(self.default, self.move())
        self.assertTrue(other.is_dir())
        self.assertFalse((self.default / 'icons').exists())
        self.assertEqual(self.new, harbor.current())
        self.assertFalse(self.pending.exists())

    def test_file_appearing_at_rmdir_survives_and_move_succeeds(self):
        self.store.save('demo', image(), 'file', 'old')
        old = self.store.directory
        remove = os.rmdir

        def race(name, *, dir_fd):
            (old / '.last-minute').write_bytes(b'mine')
            remove(name, dir_fd=dir_fd)

        with patch('os.rmdir', side_effect=race):
            self.assertEqual(old, self.move())
        self.assertEqual(b'mine', (old / '.last-minute').read_bytes())
        self.assertEqual(self.new, harbor.current())
        self.assertTrue(self.store.needs_session())

    def test_replaced_directory_is_never_removed(self):
        self.store.save('demo', image(), 'file', 'old')
        old = self.store.directory
        with self.store._directory() as fd:
            old.rename(self.default / 'held')
            old.mkdir()
            harbor_move._empty_directories(old, fd)
            self.assertTrue(old.is_dir())

    def test_move_live_readers_menu_reset_and_back(self):
        owner = IconChoices()
        choice = test_menu_icons.MenuTest.save(self)
        old = self.store.directory
        data = self.target.read_bytes()
        (old / 'mine').write_bytes(b'other')
        self.assertEqual(old, self.move())
        self.assertEqual(self.new / 'icons', owner.directory)
        self.assertEqual(data.replace(os.fsencode(old), os.fsencode(owner.directory)), self.target.read_bytes())
        self.assertEqual(({self.key: choice.digest}, True), owner.session_choices())
        self.assertEqual(['mine'], os.listdir(old))
        self.assertEqual(0o700, owner.directory.stat().st_mode & 0o777)
        self.assertEqual(0o600, (owner.directory / choice.filename).stat().st_mode & 0o777)
        owner.reset(self.key, model=self.model, expected=owner.load(self.key)[0])
        self.assertFalse(self.target.exists())
        self.assertFalse(owner.needs_session())
        (old / 'mine').unlink()
        harbor_move.save(self.manager, self.manager.get_config(), self.new, str(self.default))
        self.assertEqual(old, owner.directory)
        self.assertFalse(owner.needs_session())

    def test_return_after_replacement_and_reset_keeps_verified_pixels_but_no_selection(self):
        from PyQt5.QtCore import Qt
        red = self.store.save(self.key, image(Qt.red), 'file', 'red')
        self.store.save(self.key, image(Qt.green), 'file', 'green')
        self.move()
        self.assertFalse(self.default.exists())
        self.assertTrue((self.new / 'icons' / red.filename).exists())
        self.store.reset(self.key)
        harbor_move.save(self.manager, self.manager.get_config(), self.new, str(self.default))
        self.assertFalse(self.store.needs_session())
        self.assertFalse(self.new.exists())

    def test_return_reuses_only_verified_copy_and_preserves_it_on_rollback(self):
        from dylathleen.commons.icon_choices import _write
        choice = self.store.save(self.key, image(), 'file', 'red')
        data = (self.store.directory / choice.filename).read_bytes()
        with IconChoices.open_at(self.new / 'icons', create=True, moving=True, write=True) as fd:
            _write(fd, choice.filename, data)
        existing = self.new / 'icons' / choice.filename
        inode = existing.stat().st_ino
        with patch.object(self.manager, 'save_config', side_effect=OSError()), self.assertRaises(OSError):
            self.move()
        self.assertEqual(inode, existing.stat().st_ino)
        self.move()
        self.assertEqual(inode, existing.stat().st_ino)
        self.assertEqual(choice, self.store.load(self.key)[0])

    def test_unmarked_identical_png_is_not_adopted(self):
        choice = self.store.save(self.key, image(), 'file', 'red')
        target = self.existing_icons(self.new) / choice.filename
        data = (self.store.directory / choice.filename).read_bytes()
        target.write_bytes(data)
        with self.assertRaises(FileExistsError):
            self.move()
        self.assertEqual(data, target.read_bytes())
        self.assertEqual(self.default, harbor.current())

    def test_migrate_once_and_do_not_reimport_after_reset(self):
        legacy = IconChoices()
        legacy.directory = self.home / 'dylathleen/icons'
        choice = legacy.save(self.key, image(), 'file', 'source', model=self.model, menu=True)
        harbor_move.prepare(self.manager)
        self.assertIn(str(self.store.directory / choice.filename), self.target.read_text())
        self.store.reset(self.key, model=self.model, expected=self.store.load(self.key)[0])
        legacy.save(self.key, image(), 'file', 'old')
        harbor_move.prepare(self.manager)
        self.assertEqual((None, None), self.store.load(self.key))

    def test_untrusted_legacy_stays_put_and_new_selection_works(self):
        legacy = IconChoices()
        legacy.directory = self.home / 'dylathleen/icons'
        choice = legacy.save(self.key, image(), 'file', 'old')
        self.home.chmod(0o775)
        self.root.chmod(0o750)
        with self.assertRaises(OSError):
            harbor_move.prepare(self.manager)
        self.assertTrue((legacy.directory / choice.filename).is_file())
        self.assertFalse(self.store.needs_session())
        self.store.save(self.key, image(), 'file', 'new')
        self.home.chmod(0o755)
        harbor_move.prepare(self.manager)
        self.assertEqual('new', self.store.load(self.key)[0].location)

    def test_foreign_launcher_and_nonempty_destination_survive(self):
        choice = test_menu_icons.MenuTest.save(self)
        self.target.write_bytes(b'edited')
        with self.assertRaises(MenuError):
            self.move()
        self.assertEqual(b'edited', self.target.read_bytes())
        self.assertEqual(choice, self.store.load(self.key)[0])
        self.assertFalse(self.pending.exists())
        occupied = self.existing_icons(self.new) / 'mine'
        occupied.write_bytes(b'unrelated')
        with self.assertRaises(FileExistsError):
            self.move()
        self.assertEqual(b'unrelated', occupied.read_bytes())

    def test_rollback_after_switch_and_before_config(self):
        choice = test_menu_icons.MenuTest.save(self)
        before = self.target.read_bytes()
        with patch.object(self.manager, 'save_config', side_effect=OSError()), self.assertRaises(OSError):
            self.move()
        self.assertEqual(before, self.target.read_bytes())
        self.assertEqual(choice, self.store.load(self.key)[0])
        self.assertFalse(self.pending.exists())
        self.move()

    def test_recover_crash_either_side_of_commit(self):
        test_menu_icons.MenuTest.save(self)
        before = self.target.read_bytes()
        with patch.object(self.manager, 'save_config', side_effect=SystemExit()), self.assertRaises(SystemExit):
            self.move()
        with self.assertRaises(BlockingIOError):
            self.store.session_choices()
        harbor_move.prepare(self.manager)
        self.assertEqual(before, self.target.read_bytes())
        with patch.object(harbor_move, '_finish', side_effect=SystemExit()), self.assertRaises(SystemExit):
            self.move()
        harbor_move.prepare(self.manager)
        self.assertFalse(self.pending.exists())
        self.assertIn(str(self.new), self.target.read_text())
        self.assertEqual(self.new / 'icons', self.store.directory)
        self.assertTrue(self.store.needs_session())

    def test_unavailable_custom_root_never_falls_back_and_stale_dialog_fails(self):
        self.move()
        with self.assertRaises(ValueError):
            self.move()
        self.new.rename(self.root / 'gone')
        with self.assertRaises(OSError):
            self.store.save('new', image(), 'file', 'new')
        self.assertFalse(self.new.exists() or self.default.exists())

    def test_bad_paths_and_damaged_png(self):
        choice = self.store.save('demo', image(), 'file', 'old')
        for value in ('relative', '/tmp/../other', str(self.root), str(self.default / 'nested')):
            with self.assertRaises(ValueError):
                harbor_move.save(self.manager, self.manager.get_config(), self.default, value)
        (self.store.directory / choice.filename).write_bytes(b'bad')
        with self.assertRaises(MenuError):
            self.move()
        self.assertFalse(self.pending.exists())

    def test_window_journal_remains_reversible(self):
        self.store.save(self.key, image(), 'file', 'old')
        with self.store._directory(write=True) as fd:
            Overrides(fd, self.key).publish('Demo', 'binding', 'red', image())
        self.move()
        self.assertTrue((self.store.directory / journal(self.key)).exists())
        with self.store._directory(write=True) as fd:
            current = Overrides(fd, self.key)
            current.verify()
            current.withdraw()
        self.assertFalse((self.store.directory / journal(self.key)).exists())
