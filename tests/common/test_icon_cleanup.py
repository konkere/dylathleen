import errno
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from PyQt5.QtCore import Qt

from dylathleen.commons import menu_files
from dylathleen.commons.icon_choices import IconChoices, icon_key
from dylathleen.commons.icon_cleanup import plan
from dylathleen.commons.window_files import Overrides, folder
from dylathleen.gems.flatpak.model import FlatpakApplication
from tests.common.test_icon_choices import image
from tests.common.test_menu_icons import export


class CleanupTest(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        system = self.root / 'flatpak'
        self.home = self.root / 'share'
        env = patch.dict(os.environ, HOME=temp.name, FLATPAK_SYSTEM_DIR=str(system),
                         XDG_DATA_HOME=str(self.home), XDG_CONFIG_HOME=str(self.root / 'config'),
                         XDG_DATA_DIRS=str(system / 'exports/share'))
        env.start()
        self.addCleanup(env.stop)
        self.model = FlatpakApplication(id='org.demo.Player', installation='system', installed=True,
                                        arch='x86_64', branch='stable', origin='flathub')
        self.key = icon_key(self.model)
        self.source = export(system, self.model)
        self.target = self.home / 'applications' / self.source.name
        self.store = IconChoices()

    def save(self, menu=True, window=False):
        self.choice = self.store.save(self.key, image(), 'file', str(self.source), model=self.model, menu=menu)
        self.png = self.store.directory / self.choice.filename
        if window:
            with self.store._directory(write=True) as fd:
                Overrides(fd, self.key).publish('Demo', 'binding', self.choice.digest, image())
        return plan(self.model)

    def residue(self, cleanup):
        with self.assertLogs('dylathleen.commons.icon_cleanup', level='WARNING'):
            self.assertFalse(cleanup.apply())

    def test_preview_then_cleanup_without_lower_layer(self):
        cleanup = self.save(window=True)
        self.assertEqual(4, len(cleanup.resources))
        self.assertTrue(self.target.exists())
        (self.root / 'flatpak/exports/share/applications' / self.source.name).unlink()
        self.source.unlink()
        self.model.installed = False
        self.assertTrue(cleanup.apply())
        self.assertFalse(self.target.exists() or self.png.exists())
        self.assertEqual((None, None), self.store.load(self.key))
        for size in ('16', '32'):
            self.assertFalse((folder(size) / 'Demo.png').exists())

    def test_broken_export_vetoes_pruning(self):
        cleanup = self.save()
        self.source.unlink()
        self.residue(cleanup)
        self.assertTrue(self.png.exists())
        self.assertTrue((self.root / 'flatpak/exports/share/applications' / self.source.name).is_symlink())

    def test_interruption_after_menu_switch_and_retry(self):
        cleanup = self.save()
        with patch.object(menu_files, 'recover', side_effect=OSError):
            self.residue(cleanup)
        self.assertFalse(self.target.exists())
        self.assertTrue(cleanup.apply())
        self.assertFalse(self.png.exists())

    def test_parallel_removals_only_last_can_prune(self):
        first = self.save(menu=False)
        self.model.installation = 'user'
        self.store.save(icon_key(self.model), image(), 'theme', 'shared')
        second = plan(self.model)
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertTrue(all(pool.map(lambda p: p.apply(), (first, second))))
        self.assertFalse(self.png.exists())

    def test_shared_copy_and_unrelated_files_survive(self):
        cleanup = self.save()
        self.store.save('other', image(), 'theme', 'other')
        foreign = self.store.directory / 'extra.png'
        foreign.write_bytes(b'foreign')
        self.assertTrue(cleanup.apply())
        self.assertTrue(self.png.exists())
        self.assertEqual(self.choice.digest, self.store.load('other')[0].digest)
        self.assertEqual(b'foreign', foreign.read_bytes())
        self.assertTrue(self.source.exists())

    def test_pinned_copy_prevents_pruning_and_retry_rechecks(self):
        cleanup = self.save()
        pinned = self.root / 'config/xfce4/panel/launcher-23/copy.desktop'
        pinned.parent.mkdir(parents=True)
        pinned.write_bytes(self.target.read_bytes())
        self.residue(cleanup)
        self.assertFalse(self.target.exists())
        self.assertIsNone(self.store.load(self.key)[0])
        self.assertTrue(self.png.exists())
        pinned.unlink()
        self.assertTrue(cleanup.apply())
        self.assertFalse(self.png.exists())

    def test_localized_desktop_and_indirect_icon_reference_protect_png(self):
        cleanup = self.save(menu=False)
        config = self.root / 'config'
        config.mkdir()
        (config / 'user-dirs.dirs').write_text('XDG_DESKTOP_DIR="$HOME/Рабочий стол"\n')
        desktop = self.root / 'Рабочий стол'
        desktop.mkdir()
        link = self.root / 'alias.png'
        link.symlink_to(self.png)
        pinned = desktop / 'copy.desktop'
        pinned.write_text(f'[Desktop Entry]\nIcon[ru]={link}\n')
        self.residue(cleanup)
        self.assertTrue(link.is_file())
        self.assertTrue(self.png.exists())

    def test_failure_unlinking_staged_copy_keeps_it_available_for_retry(self):
        cleanup = self.save(menu=False)
        unlink = os.unlink

        def fail(name, **kwargs):
            if name.startswith('.retired-'):
                raise OSError()
            unlink(name, **kwargs)

        with patch('os.unlink', side_effect=fail):
            self.residue(cleanup)
        self.assertTrue(self.png.exists())
        self.assertTrue(cleanup.apply())
        self.assertFalse(self.png.exists())

    def test_conflict_log_protects_both_possible_dependencies(self):
        cleanup = self.save(menu=False)
        conflict = self.store.directory / '.menu-conflict-1.json'
        conflict.write_text('{}')
        self.residue(cleanup)
        self.assertTrue(self.png.exists())
        self.assertTrue(conflict.exists())

    def test_more_recent_selection_before_cleanup_or_retry_wins(self):
        cleanup = self.save()
        new = self.store.save(self.key, image(Qt.green), 'theme', 'new', model=self.model,
                              expected=self.choice, menu=True)
        self.residue(cleanup)
        self.assertEqual(new, self.store.load(self.key)[0])
        self.assertIn(new.filename, self.target.read_text())

    def test_interruption_after_menu_before_window_and_retry(self):
        cleanup = self.save(window=True)
        with patch.object(Overrides, 'withdraw', side_effect=OSError):
            self.residue(cleanup)
        self.assertFalse(self.target.exists())
        self.assertIsNone(self.store.load(self.key)[0].menu)
        self.assertTrue(self.png.exists())
        self.assertTrue(cleanup.apply())
        self.assertFalse(self.png.exists())

    def test_foreign_window_preserved_after_partial_withdrawal(self):
        cleanup = self.save(window=True)
        small = folder('16') / 'Demo.png'
        small.write_bytes(b'foreign')
        self.residue(cleanup)
        self.residue(cleanup)
        self.assertTrue(self.png.exists())
        self.assertEqual(b'foreign', small.read_bytes())
        self.assertFalse((folder('32') / 'Demo.png').exists())

    def test_edited_menu_keeps_png_and_binding(self):
        cleanup = self.save()
        changed = self.target.read_bytes() + b'# edited'
        self.target.write_bytes(changed)
        self.residue(cleanup)
        self.assertEqual(changed, self.target.read_bytes())
        self.assertEqual(self.choice, self.store.load(self.key)[0])

    def test_no_xattr_keeps_unproven_private_png(self):
        with patch('os.setxattr', side_effect=OSError(errno.ENOTSUP, 'unsupported')):
            cleanup = self.save()
        self.residue(cleanup)
        self.assertFalse(self.target.exists())
        self.assertTrue(self.png.is_file())

    def test_identical_replacement_before_preview_is_not_ours(self):
        self.save(menu=False)
        other = self.root / 'other'
        other.write_bytes(self.png.read_bytes())
        other.replace(self.png)
        self.residue(plan(self.model))
        self.assertTrue(self.png.is_file())

    def test_hardlink_and_symlink_are_not_pruned(self):
        cleanup = self.save(menu=False)
        link = self.root / 'other'
        os.link(self.png, link)
        self.residue(cleanup)
        self.assertTrue(self.png.is_file())
        self.png.unlink()
        self.png.symlink_to(link)
        self.residue(cleanup)
        self.assertTrue(self.png.is_symlink() and link.exists())

    def test_preview_never_recovers_an_interrupted_publication(self):
        with patch.object(menu_files, 'recover', side_effect=OSError), self.assertRaises(OSError):
            self.save()
        index = self.store.directory / 'choices-v1.json'
        original = index.read_bytes()
        with self.assertLogs('dylathleen.commons.icon_cleanup', level='WARNING'):
            self.assertFalse(plan(self.model).enabled)
        self.assertEqual(original, index.read_bytes())
        self.assertTrue(self.target.is_file())
