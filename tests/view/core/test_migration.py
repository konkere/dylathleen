import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import yaml

from dylathleen.view.core import migration
from dylathleen.view.qt.inventory_snapshot import load_inventory


class MigrationTest(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        home = Path(folder.name)
        self.old = home / 'config/dylathleen-preview'
        self.cache = home / 'cache/dylathleen-preview'
        self.profile = SimpleNamespace(config_dir=home / 'stable', cache_dir=home / 'cache/stable', preview=False)
        self.state = home / 'data/preview-migration-v1'
        for path in (self.old, self.cache, self.profile.config_dir):
            path.mkdir(parents=True)
        for override in (patch.dict(os.environ, XDG_CONFIG_HOME=str(self.old.parent),
                                    XDG_CACHE_HOME=str(self.cache.parent)),
                         patch.object(migration, 'SHARED_FILES_DIR', home / 'data'),
                         patch.object(migration, 'get_profile', return_value=self.profile),
                         patch.object(os, 'geteuid', return_value=1000)):
            override.start()
            self.addCleanup(override.stop)

    def test_import_only_interface_preferences_once_and_keep_originals(self):
        target = self.profile.config_dir / 'config.yml'
        stable = dict(locale='ru', gems=['bin'], updates={'periodic_interval': 35},
                      ui=dict(theme='light', tray={'default_icon': 'original'}, table={'other': 3}))
        before = yaml.safe_dump(stable).encode()
        target.write_bytes(before)
        appearance = dict(theme='workspace-dark', font_family='Test', font_size=11,
                          auto_scale=True, hdpi=False, scale_factor=1.25, table={'max_displayed': 24})
        source = self.old / 'config.yml'
        source.write_text(yaml.safe_dump(dict(ui=dict(appearance, tray={}), locale='en', gems=[],
                                              updates={'periodic_interval': 0}, store_root_password=True)))
        windows = self.profile.config_dir / 'windows.ini'
        windows.write_bytes(b'old')
        (self.old / windows.name).write_text('[General]\nmanage_window_view=full\n[packages]\nsort=NAME\n')
        originals = {p: p.read_bytes() for p in self.old.iterdir()}
        migration.migrate_preview()
        self.assertEqual(before, (self.state / target.name).read_bytes())
        self.assertEqual(b'old', (self.state / windows.name).read_bytes())
        stable['ui'].update(appearance)
        stable['ui']['table']['other'] = 3
        self.assertEqual(stable, yaml.safe_load(target.read_bytes()))
        self.assertEqual(originals[self.old / windows.name], windows.read_bytes())
        target.write_text('locale: en')
        windows.unlink()
        migration.migrate_preview()
        self.assertFalse(windows.exists())
        self.assertEqual('locale: en', target.read_text())
        self.assertEqual(originals, {p: p.read_bytes() for p in self.old.iterdir()})

    def test_preview_inventory_is_display_only_and_pruned_in_new_cache_only(self):
        name = 'installed-v1.json'
        data = '[["Editor", "1", "flatpak"], ["Tool", "2", "debget"]]'
        (self.cache / name).write_text(data)
        migration.migrate_preview()
        with patch('dylathleen.view.qt.inventory_snapshot.get_profile', return_value=self.profile):
            self.assertEqual([('Editor', '1', 'Flatpak')], load_inventory({'flatpak'}, prune=True))
            self.assertEqual([], load_inventory({'debget'}))
        self.assertEqual(data, (self.cache / name).read_text())

    def test_malformed_preview_cannot_replace_stable_or_import_future_snapshot(self):
        target = self.profile.config_dir / 'config.yml'
        target.write_text('locale: ru')
        (self.old / target.name).write_text('ui: [')
        (self.cache / 'installed-v1.json').write_text('[["A","1","unknown"]]')
        migration.migrate_preview()
        self.assertEqual('locale: ru', target.read_text())
        self.assertFalse(self.profile.cache_dir.exists())

    def test_reset_does_not_resurrect_preview(self):
        (self.old / 'windows.ini').write_bytes(b'old')
        migration.migrate_preview(reset=True)
        migration.migrate_preview()
        self.assertFalse((self.profile.config_dir / 'windows.ini').exists())

    def test_backup_before_stable_only_startup_normalizes_the_theme(self):
        target = self.profile.config_dir / 'config.yml'
        before = b'ui: {theme: knight, qt_style: fusion}\n'
        target.write_bytes(before)
        migration.migrate_preview()
        self.assertEqual(before, target.read_bytes())
        target.write_text('ui: {theme: workspace-dark}')
        (self.old / target.name).write_text('ui: {theme: light}')
        migration.migrate_preview()
        self.assertEqual(before, (self.state / target.name).read_bytes())
        self.assertEqual('ui: {theme: workspace-dark}', target.read_text())
