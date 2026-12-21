from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import Mock, patch

from dylathleen.gems.flatpak.controller import FlatpakManager
from dylathleen.gems.flatpak.model import FlatpakApplication
from dylathleen.view.util.cache import DefaultMemoryCache
from dylathleen.view.util.disk import AsyncDiskCacheLoader


class FlatpakIconsTest(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.base = dict(id='org.example.Test', arch='x86_64', branch='stable', origin='repo', installation='user')
        self.app = FlatpakApplication(installed=True, **self.base)
        self.branch = self.root / 'app/org.example.Test/x86_64/stable'
        self.active = self.branch / 'active'
        self.active.mkdir(parents=True)
        self.relative = 'icons/hicolor/scalable/apps/org.example.Test.svg'

    def candidates(self):
        with patch.dict('os.environ', FLATPAK_USER_DIR=str(self.root)):
            return list(self.app.get_local_icons().candidates(1024, Event()))

    def test_scoped_metadata_survives_cleanup_of_another_installation(self):
        manager = FlatpakManager(Mock())
        cache = manager.api_cache = DefaultMemoryCache(-1)
        loader = AsyncDiskCacheLoader({FlatpakApplication: cache}, Mock())
        with patch('dylathleen.api.abstract.model.CACHE_DIR', str(self.root)):
            rows = [dict(self.base, **delta) for delta in
                    ({}, {'branch': 'beta'}, {'installation': 'system'}, {'arch': 'i386'}, {'origin': 'other'},
                     {'commit': 'a' * 12})]
            for i, row in enumerate(rows):
                app = FlatpakApplication(installed=True, **row)
                app.icon_url = f'https://example.invalid/{i}'
                manager.cache_to_disk(app, str(i).encode(), only_icon=False)
                loaded, _ = manager._map_to_model(row, True, loader, internet=False)
                self.assertEqual(app.icon_url, loaded.icon_url)
            self.assertEqual(len(rows), len(cache.keys()))
            manager.clean_cache_for(self.app)
            self.assertFalse(Path(self.app.get_disk_cache_path()).exists())
            self.assertIsNone(cache.get(self.app.get_cache_key()))
            for i, row in enumerate(rows[1:], 1):
                loaded, _ = manager._map_to_model(row, True, None, internet=False)
                self.assertEqual(f'https://example.invalid/{i}', loaded.icon_url)
                self.assertEqual(str(i), Path(loaded.get_disk_icon_path()).read_text())

    def test_only_exports_for_the_active_ref_and_appstream_for_its_origin(self):
        export = self.root / 'exports/share' / self.relative
        export.parent.mkdir(parents=True)
        other = self.branch.parent / 'beta.svg'
        other.touch()
        export.symlink_to(other)
        for origin in ('flathub', 'repo'):
            catalogue = self.root / f'appstream/{origin}/x86_64/active/icons/128x128/org.example.Test.png'
            catalogue.parent.mkdir(parents=True)
            catalogue.touch()
        self.assertEqual([catalogue], self.candidates())
        own = self.active / 'image.svg'
        own.touch()
        export.unlink()
        export.symlink_to(own)
        self.assertEqual([own, catalogue], self.candidates())
        self.app.origin = '../repo'
        self.assertEqual([own], self.candidates())
        self.app.commit = 'b' * 12
        self.assertEqual([], self.candidates())

    def test_only_installed_application_refs_with_safe_paths_are_eligible(self):
        for delta in ({'runtime': True}, {'partial': True}, {'update_component': True}, {'installed': False},
                      {'branch': '..'}, {'arch': 'foo/bar'}, {'id': '../name'}, {'installation': 'elsewhere'}):
            app = FlatpakApplication(**{**self.base, 'installed': True, **delta})
            self.assertIsNone(app.get_local_icons(), delta)
