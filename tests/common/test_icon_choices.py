import os
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QImage

from dylathleen.commons.app_launch import LaunchProfiles
from dylathleen.commons.icon_choices import IconChoices, icon_key
from dylathleen.gems.appimage.model import AppImage
from dylathleen.gems.bin.controller import BinManager
from dylathleen.gems.bin.model import BinApplication
from dylathleen.gems.debget.model import DebGetApplication
from dylathleen.gems.flatpak.model import FlatpakApplication
from dylathleen.gems.snap.model import SnapApplication
from dylathleen.view.core.profile import get_profile


def image(color=Qt.red):
    result = QImage(72, 72, QImage.Format_ARGB32)
    result.fill(color)
    return result


class IconChoicesTest(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        env = patch.dict(os.environ, HOME=directory.name, XDG_DATA_HOME=str(self.root / 'data'))
        env.start()
        self.addCleanup(env.stop)
        self.store = IconChoices()
        self.app = AppImage(name='Plex', install_id='one', installed=True)
        self.key = icon_key(self.app)

    def test_restart_after_original_removed_and_app_moved_or_updated(self):
        original = self.root / 'Plex.png'
        image().save(str(original))
        choice = self.store.save(self.key, QImage(str(original)), 'file', str(original))
        original.unlink()
        self.app.version = '2'
        self.app.install_dir = '/other/path'
        self.app.name = 'New display name'
        metadata, saved = IconChoices().load(icon_key(self.app))
        self.assertEqual(choice, metadata)
        self.assertEqual(('file', str(original)), (metadata.source, metadata.location))
        self.assertEqual(Qt.red, saved.pixelColor(0, 0))
        self.assertEqual(0o600, (self.store.directory / choice.filename).stat().st_mode & 0o777)
        self.app.install_id = 'two'
        self.assertEqual((None, None), self.store.load(icon_key(self.app)))

    def test_no_write_on_read_or_reset_of_absent_choice_and_profile_isolation(self):
        self.store.load(self.key)
        self.store.reset(self.key)
        self.assertFalse(self.store.directory.exists())
        self.store.save(self.key, image(), 'theme', 'player')
        preview = replace(get_profile(), command='dylathleen-preview')
        with patch('dylathleen.commons.icon_choices.get_profile', return_value=preview):
            self.assertEqual((None, None), IconChoices().load(self.key))
        with patch.dict(os.environ, XDG_DATA_HOME='relative'):
            self.assertEqual(self.root / '.local/share/dylathleen/icons', IconChoices().directory)

    def test_shared_copy_replace_and_reset_only_affect_one_binding(self):
        other = icon_key(AppImage(name='Plex', install_id='two', installed=True))
        first = self.store.save(self.key, image(), 'theme', 'player')
        second = self.store.save(other, image(), 'file', '/tmp/other')
        self.assertEqual(first.digest, second.digest)
        self.store.save(self.key, image(Qt.green), 'theme', 'other')
        self.assertEqual(Qt.green, self.store.load(self.key)[1].pixelColor(0, 0))
        self.store.reset(self.key)
        self.assertEqual((None, None), self.store.load(self.key))
        self.assertEqual(second, self.store.load(other)[0])
        self.assertEqual(Qt.red, self.store.load(other)[1].pixelColor(0, 0))

    def test_interrupted_invalid_or_oversized_replacement_preserves_selection(self):
        first = self.store.save(self.key, image(), 'theme', 'player')
        for bad in (QImage(), QImage(4097, 1, QImage.Format_RGB32)):
            with self.assertRaises(ValueError):
                self.store.save(self.key, bad, 'theme', 'bad')
        with patch('os.replace', side_effect=OSError), self.assertRaises(OSError):
            self.store.save(self.key, image(Qt.blue), 'theme', 'different')
        self.assertEqual(first, self.store.load(self.key)[0])
        self.assertFalse(list(self.store.directory.glob('.*')))

    def test_modified_copy_link_and_corrupt_index_are_never_overwritten(self):
        choice = self.store.save(self.key, image(), 'theme', 'player')
        copy = self.store.directory / choice.filename
        outside = self.root / 'outside'
        copy.rename(outside)
        copy.symlink_to(outside)
        with self.assertRaises(OSError):
            self.store.load(self.key)
        copy.unlink()
        os.link(outside, copy)
        with self.assertRaises(ValueError):
            self.store.load(self.key)
        outside.unlink()
        copy.write_bytes(b'changed')
        with self.assertRaises(ValueError):
            self.store.save(self.key, image(), 'theme', 'player')
        self.assertEqual(b'changed', copy.read_bytes())
        index, = self.store.directory.glob('*.json')
        index.write_bytes(b'{')
        with self.assertRaises(ValueError):
            self.store.reset(self.key)
        self.assertEqual(b'{', index.read_bytes())

    def test_parallel_updates_preserve_each_installation(self):
        keys = [icon_key(AppImage(installed=True, install_id=str(i))) for i in range(12)]
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda key: IconChoices().save(key, image(), 'theme', key), keys))
        for key in keys:
            self.assertEqual(key, self.store.load(key)[0].location)

    def test_flatpak_target_origin_and_application_only(self):
        model = FlatpakApplication(id='org.example.Plex', installation='user', arch='x86_64', branch='stable',
                                   installed=True, origin='flathub', name='Plex')
        key = icon_key(model)
        self.assertIsNotNone(key)
        model.commit = 'b' * 64
        self.assertEqual(key, icon_key(model))
        for attr, value in (('installation', 'system'), ('id', 'org.example.Other'), ('arch', 'aarch64'),
                            ('branch', 'beta'), ('origin', 'other')):
            with patch.object(model, attr, value):
                self.assertNotEqual(key, icon_key(model))
        for attr in ('runtime', 'partial', 'update_component'):
            with patch.object(model, attr, True):
                self.assertIsNone(icon_key(model))
        model.installed = False
        with self.assertRaises(ValueError):
            self.store.save(icon_key(model), image(), 'file', 'unused')

    def test_snap_instance_store_id_local_install_and_deb_architecture(self):
        snap = SnapApplication(name='player', id='store', app=True, installed=True, rev='1')
        key = icon_key(snap)
        self.assertIsNotNone(key)
        snap.rev = '2'
        self.assertEqual(key, icon_key(snap))
        with patch.object(snap, 'name', 'player_work'):
            self.assertNotEqual(key, icon_key(snap))
        snap.id = 'other'
        self.assertNotEqual(key, icon_key(snap))
        snap.id = None
        self.assertIsNone(icon_key(snap))
        snap.install_date = '2026-12-01'
        local = icon_key(snap)
        snap.install_date = '2026-12-21'
        self.assertNotEqual(local, icon_key(snap))
        deb = DebGetApplication('player', None, ('1', 'installed'), 'github', None, {})
        self.assertIsNone(icon_key(deb))
        deb.architecture = 'amd64'
        first = icon_key(deb)
        self.assertIsNotNone(first)
        deb.name = 'New display name'
        self.assertEqual(first, icon_key(deb))
        deb.architecture = 'arm64'
        self.assertNotEqual(first, icon_key(deb))

    def test_bin_move_rollback_and_conflicting_destination(self):
        i18n = defaultdict(str)
        manager = BinManager(SimpleNamespace(i18n=i18n, logger=Mock()))
        manager.settings_path = self.root / 'bin.json'
        manager.launcher.profiles = LaunchProfiles(self.root / 'launch.json')
        destination = self.root / 'new'
        key = '$HOME/.local/bin/tool'
        entry = dict(url='https://github.com/user/tool/releases/tag/v1', version='v1')
        registry = manager.registries[False] = Mock()
        registry.read.return_value = {'bins': {key: entry}}
        old = icon_key(BinApplication(key, entry, False, i18n))
        new = icon_key(BinApplication(str(destination / 'tool'), entry, False, i18n))
        self.assertNotEqual(old, icon_key(BinApplication(key, entry, True, i18n)))
        self.assertNotEqual(old, icon_key(BinApplication(key, dict(entry, url='https://github.com/user/other'),
                                                        False, i18n)))
        updated = dict(entry, url=entry['url'].replace('v1', 'v2'), version='v2', hash='new')
        self.assertEqual(old, icon_key(BinApplication(key, updated, False, i18n)))
        selected = self.store.save(old, image(), 'theme', 'player')
        view, = manager.get_settings()
        view.component.components[0].components[0].set_value(str(destination))
        self.store.save(new, image(Qt.green), 'theme', 'other')
        self.assertFalse(manager.save_settings(view.component)[0])
        registry.migrate.assert_not_called()
        self.store.reset(new)
        registry.migrate.side_effect = OSError('migration failed')
        self.assertFalse(manager.save_settings(view.component)[0])
        self.assertEqual(selected, self.store.load(old)[0])
        self.assertIsNone(self.store.load(new)[0])
        registry.migrate.side_effect = None
        self.assertTrue(manager.save_settings(view.component)[0])
        self.assertEqual(selected, self.store.load(new)[0])
        self.assertIsNone(self.store.load(old)[0])
