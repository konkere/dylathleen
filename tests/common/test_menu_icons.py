import json
import os
from collections import defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from PyQt5.QtCore import Qt

from dylathleen.commons import menu_files, menu_icons
from dylathleen.commons.app_launch import ApplicationLauncher
from dylathleen.commons.desktop_entry import DesktopCatalogue
from dylathleen.commons.icon_choices import IconChoices, icon_key
from dylathleen.commons.menu_entries import MenuError
from dylathleen.gems.bin.model import BinApplication
from dylathleen.gems.debget import catalogue
from dylathleen.gems.debget.model import DebGetApplication
from dylathleen.gems.flatpak.model import FlatpakApplication
from dylathleen.gems.snap import icons
from dylathleen.gems.snap.model import SnapApplication
from dylathleen.gems.snap.snapd import SnapdClient
from tests.common.test_icon_choices import image


def export(root, app):
    active = root / 'app' / app.get_local_icons().target.ref / 'active'
    source = active / 'export/share/applications' / (app.id + '.desktop')
    source.parent.mkdir(parents=True)
    source.write_text(f'[Desktop Entry]\nType=Application\nName=Demo\nName[ru]=Демо\nX-Flatpak={app.id}\n'
                      f'Exec=/usr/bin/flatpak run --branch={app.branch} --arch={app.arch} {app.id} %U\n'
                      'StartupWMClass=demo\nIcon=demo\nIcon[ru]=local\nMimeType=text/plain;\nActions=Test;\n'
                      '[Desktop Action Test]\nName=Test\nExec=/bin/true\nIcon=action\n')
    link = root / 'exports/share/applications' / source.name
    link.parent.mkdir(parents=True)
    link.symlink_to(source)
    return source


class MenuTest(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.system = self.root / 'flatpak'
        self.share = self.system / 'exports/share'
        self.home = self.root / 'home'
        self.user = self.home / 'applications'
        env = patch.dict(os.environ, HOME=str(self.root), FLATPAK_SYSTEM_DIR=str(self.system),
                         XDG_DATA_HOME=str(self.home), XDG_DATA_DIRS=str(self.share))
        env.start()
        self.addCleanup(env.stop)
        self.model = FlatpakApplication(id='org.demo.Player', installation='system', installed=True,
                                        arch='x86_64', branch='stable', origin='flathub')
        self.key = icon_key(self.model)
        self.source = export(self.system, self.model)
        self.original = self.source.read_bytes()
        self.target = self.user / self.source.name
        self.store = IconChoices()

    def save(self, old=None, color=Qt.red, **options):
        return self.store.save(self.key, image(color), 'theme', 'player', model=self.model,
                               expected=old, menu=True, **options)

    def test_follow_toggle_reset_and_launch_metadata(self):
        one = self.store.save(self.key, image(), 'file', 'gone')
        self.assertFalse(self.target.exists())
        two = self.store.set_menu(self.key, model=self.model, expected=one, menu=True)
        self.assertEqual(self.original.replace(b'Icon=demo', b'Icon=' + os.fsencode(self.store.directory / one.filename))
                         .replace(b'Icon[ru]=local', b'Icon[ru]=' + os.fsencode(self.store.directory / one.filename)),
                         self.target.read_bytes())
        self.assertEqual(two, IconChoices().load(self.key)[0])
        self.assertIsNone(menu_icons.status(two))
        three = self.save(two, Qt.green)
        self.assertIn(three.filename, self.target.read_text())
        self.assertNotIn(one.filename, self.target.read_text())
        with self.assertRaises(MenuError):
            self.save(two)
        four = self.store.set_menu(self.key, model=self.model, expected=three, menu=False)
        self.assertFalse(self.target.exists())
        self.assertEqual(three.digest, four.digest)
        self.assertIsNone(four.menu)
        five = self.save(four)
        self.store.reset(self.key, model=self.model, expected=five)
        self.assertFalse(self.target.exists())
        self.assertEqual((None, None), self.store.load(self.key))
        self.assertEqual(self.original, self.source.read_bytes())

    def test_lower_update_requires_current_approval_and_removal_reveals_latest(self):
        one = self.save()
        self.source.write_bytes(self.original.replace(b'%U', b'--new %U'))
        approval = menu_icons.status(one)
        with self.assertRaisesRegex(MenuError, 'changed'):
            self.save(one)
        self.assertNotIn('--new', self.target.read_text())
        self.source.write_bytes(self.source.read_bytes() + b'# update\n')
        with self.assertRaises(MenuError):
            self.save(one, approved=approval)
        two = self.save(one, approved=menu_icons.status(one))
        self.assertIn('--new', self.target.read_text())
        self.source.write_bytes(self.original.replace(b'%U', b'--latest %U'))
        self.store.reset(self.key, model=self.model, expected=two)
        self.assertFalse(self.target.exists())
        self.assertIn('--latest', self.source.read_text())

    def test_user_links_hidden_entries_and_same_id_subpaths_block_publish(self):
        self.user.mkdir(parents=True)
        self.target.symlink_to(self.root / 'missing')
        with self.assertRaises(MenuError):
            self.save()
        self.assertTrue(self.target.is_symlink())
        self.target.unlink()
        self.target.write_text('[Desktop Entry]\nHidden=true\n')
        with self.assertRaises(MenuError):
            self.save()
        self.assertIn('Hidden=true', self.target.read_text())
        self.target.unlink()
        for code in (b'%k', b'%i'):
            self.source.write_bytes(self.original.replace(b'%U', code))
            with self.assertRaisesRegex(MenuError, 'arguments'):
                self.save()
        self.assertFalse(self.target.exists())

    def test_foreign_edit_and_identical_copy_are_preserved(self):
        choice = self.save()
        original = self.target.read_bytes()
        for content in (b'edited', original):
            other = self.user / 'other'
            other.write_bytes(content)
            other.replace(self.target)
            for op in (lambda: self.save(choice), lambda: self.store.reset(self.key, model=self.model, expected=choice)):
                with self.assertRaises(MenuError):
                    op()
                self.assertEqual(content, self.target.read_bytes())
            self.assertEqual('conflict', menu_icons.status(choice))

    def test_recovery_before_and_after_desktop_switch(self):
        with patch.object(menu_files, '_rename', side_effect=OSError):
            with self.assertRaises(OSError):
                self.save()
        self.assertEqual((None, None), IconChoices().load(self.key))
        self.assertEqual([], list(self.user.iterdir()))
        for color in (Qt.red, Qt.green, None):
            old = self.store.load(self.key)[0]
            with patch.object(menu_files, 'recover', side_effect=OSError):
                with self.assertRaises(OSError):
                    if color is None:
                        self.store.reset(self.key, model=self.model, expected=old)
                    else:
                        self.save(old, color)
            current, pixels = IconChoices().load(self.key)
            if color is not None:
                self.assertIn(current.filename, self.target.read_text())
                self.assertEqual(color, pixels.pixelColor(0, 0))
            else:
                self.assertFalse(self.target.exists())
            self.assertFalse(list(self.user.glob('.dylathleen-menu-*')))

    def test_interrupted_replacement_then_foreign_edit_isolated_from_other_choices(self):
        other = self.store.save('other', image(), 'file', 'other')
        first = self.save()
        with patch.object(menu_files, 'recover', side_effect=OSError):
            with self.assertRaises(OSError):
                self.save(first, Qt.green)
        self.target.write_bytes(b'changed outside the application')
        with self.assertLogs('dylathleen.commons.icon_choices', level='WARNING'):
            self.assertEqual(other, IconChoices().load('other')[0])
        self.assertEqual(first, self.store.load(self.key)[0])
        self.assertEqual('conflict', menu_icons.status(first))
        conflict, = self.store.directory.glob('.menu-conflict-*.json')
        pending = json.loads(conflict.read_text())
        self.assertEqual(self.key, pending['key'])
        self.assertTrue((self.user / pending['temporary']).is_file())
        self.store.reset('other')
        self.assertEqual(b'changed outside the application', self.target.read_bytes())

    def test_substituted_link_allows_explicit_personal_reset_without_touching_link(self):
        choice = self.save()
        self.target.unlink()
        self.target.symlink_to(self.source)
        with self.assertRaises(MenuError) as raised:
            self.store.reset(self.key, model=self.model, expected=choice, allow_detach=True)
        self.assertTrue(raised.exception.personal_saved)
        self.assertEqual((None, None), self.store.load(self.key))
        self.assertTrue(self.target.is_symlink())
        self.assertEqual(self.original, self.source.read_bytes())

    def test_hardlink_and_missing_xattr_support(self):
        with patch.object(os, 'setxattr', side_effect=OSError(95, 'not supported')):
            choice = self.save()
        self.assertFalse(choice.menu['marked'])
        alias = self.root / 'alias'
        alias.hardlink_to(self.target)
        with self.assertRaises(MenuError):
            self.save(choice)
        alias.unlink()
        self.store.reset(self.key, model=self.model, expected=choice)
        self.assertFalse(self.target.exists())

    def test_deb_and_bin_keep_profile_and_automatic_icon_on_native_entry(self):
        folder = self.share / 'applications'
        path = folder / 'demo-player.desktop'
        path.write_text('[Desktop Entry]\nName=Demo\nType=Application\nExec=/bin/true\nIcon=stock\n')
        deb = DebGetApplication('demo', None, ('1', 'installed'), 'github', None, {})
        deb.architecture = 'amd64'
        entry = dict(path='/bin/true', url='https://github.com/user/tool/releases/tag/1')
        binary = BinApplication(entry['path'], entry, False, defaultdict(str))
        registry = self.root / 'bin.json'
        registry.write_text(json.dumps({'bins': {'/bin/true': entry}}))
        with (patch.object(catalogue, 'installed_architectures', return_value={'demo': 'amd64'}),
              patch.object(catalogue, 'installed_files', return_value=(str(path),)),
              patch.dict(os.environ, BIN_CONFIG=str(registry))):
            for model in (deb, binary):
                launcher = ApplicationLauncher({})
                def populate():
                    launcher.populate(model, DesktopCatalogue(), {launcher.key(model): {'desktop': str(path)}},
                                      files=(str(path),) if model is deb else (),
                                      managed_path=None if model is deb else '/bin/true')
                populate()
                key = icon_key(model)
                choice = self.store.save(key, image(), 'file', 'player', menu=True, model=model)
                populate()
                self.assertEqual(str(path), model.launch_state.command.desktop)
                self.assertEqual('stock', model.get_local_icons().name)
                self.store.reset(key, expected=choice, model=model)
                shadow = self.user / 'demo/player.desktop'
                shadow.parent.mkdir(exist_ok=True)
                shadow.write_text('broken')
                with self.assertRaises(MenuError):
                    self.store.save(key, image(), 'file', 'player', menu=True, model=model)
                shadow.unlink()

    def test_snap_instance_selector_and_revision(self):
        from dylathleen.commons.app_launch import LaunchState
        from dylathleen.commons.desktop_entry import LaunchCommand
        path = self.share / 'applications/demo_work_demo.desktop'
        path.write_text('[Desktop Entry]\nName=Demo\nType=Application\nExec=/snap/bin/demo_work\n'
                        'X-SnapInstanceName=demo_work\nX-SnapAppName=demo\n')
        app = SnapApplication(name='demo_work', id='store', app=True, installed=True, rev='5')
        app.launch_state = LaunchState(LaunchCommand((), False, 'snap', str(path), selector='demo_work'))
        key = icon_key(app)
        with (patch.object(icons, 'DESKTOP_DIR', path.parent),
              patch.object(SnapdClient, 'list_all_snaps', return_value=[dict(name=app.name, id='store', revision=5)])):
            app.rev = '4'
            with self.assertRaises(MenuError):
                self.store.save(key, image(), 'theme', 'player', model=app, menu=True)
            app.rev = '5'
            choice = self.store.save(key, image(), 'theme', 'player', model=app, menu=True)
            self.assertIn(choice.filename, (self.user / path.name).read_text())
