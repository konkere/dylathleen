import os
from collections import defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import patch

from dylathleen.commons.app_launch import ApplicationLauncher
from dylathleen.commons.desktop_entry import DesktopCatalogue
from dylathleen.gems.bin.model import BinApplication
from dylathleen.gems.debget.model import DebGetApplication


class DesktopIconsTest(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.apps = self.root / 'applications'
        self.apps.mkdir()
        self.launcher = ApplicationLauncher({})
        self.deb = DebGetApplication('sunflower', None, ('1', 'installed'), 'github', None, {})
        self.program = self.root / 'tool'
        self.program.touch(mode=0o755)
        self.binary = BinApplication(str(self.program), {}, False, defaultdict(str))

    def entry(self, path, icon, executable='/bin/true'):
        path.write_text(f'[Desktop Entry]\nType=Application\nName=App\nExec={executable} %i\nIcon={icon}\n')
        return str(path)

    def test_sunflower_hicolor_and_pixmaps_with_shadowed_packaged_copy(self):
        path = self.apps / 'sunflower.desktop'
        files = [self.entry(path, 'sunflower'), self.entry(self.root / path.name, 'sunflower')]
        user = self.root / 'user'
        user.mkdir()
        profiles = {self.launcher.key(self.deb): {'desktop': files[1]}}
        self.launcher.populate(self.deb, DesktopCatalogue((user, self.apps)), profiles, files=files)
        self.assertFalse(self.deb.supports_disk_cache())
        svg = self.root / 'icons/hicolor/scalable/apps/sunflower.svg'
        png = self.root / 'pixmaps/sunflower.png'
        for icon in (png, svg):
            icon.parent.mkdir(parents=True)
            icon.touch()
        with patch.dict(os.environ, HOME=str(user), XDG_DATA_HOME=str(user), XDG_DATA_DIRS=str(self.root)):
            self.assertEqual([svg, png], list(self.deb.get_local_icons().candidates(1024, Event())))
        for text in ('[Desktop Entry]\nHidden=true', 'broken'):
            (user / path.name).write_text(text)
            self.launcher.populate(self.deb, DesktopCatalogue((user, self.apps)), {}, files=files)
            self.assertIsNone(self.deb.get_local_icons())

    def test_different_icons_require_selection_but_one_shared_icon_is_safe(self):
        one, two = self.apps / 'one.desktop', self.apps / 'two.desktop'
        files = [self.entry(one, 'tool'), self.entry(two, 'tray')]
        self.launcher.populate(self.deb, DesktopCatalogue((self.apps,)), {}, files=files)
        self.assertIsNone(self.deb.get_local_icons())
        profiles = {self.launcher.key(self.deb): {'desktop': str(two)}}
        self.launcher.populate(self.deb, DesktopCatalogue((self.apps,)), profiles, files=files)
        self.assertEqual('tray', self.deb.get_local_icons().name)
        self.assertEqual(('--icon', 'tray'), self.deb.launch_state.command.argv[-2:])
        self.entry(two, 'tool')
        self.launcher.populate(self.deb, DesktopCatalogue((self.apps,)), {}, files=files)
        self.assertEqual('tool', self.deb.get_local_icons().name)
        self.assertFalse(self.deb.can_be_run())

    def test_bin_sidecar_requires_bound_executable_and_honours_migration(self):
        sidecar = self.program.with_suffix('.desktop')
        logo = self.root / 'tool.png'
        logo.touch()
        for executable in (None, '/bin/true'):
            if executable:
                self.entry(sidecar, logo, executable)
            self.launcher.populate(self.binary, DesktopCatalogue(()), {}, managed_path=str(self.program))
            self.assertIsNone(self.binary.get_local_icons())
        self.entry(sidecar, logo, '/old/tool')
        profiles = {self.launcher.key(self.binary): {'previous_paths': ['/old/tool']}}
        self.launcher.populate(self.binary, DesktopCatalogue(()), profiles, managed_path=str(self.program))
        self.assertEqual([logo], list(self.binary.get_local_icons().candidates(1024, Event())))
        self.entry(sidecar, '../tool.png', self.program)
        self.launcher.populate(self.binary, DesktopCatalogue(()), {}, managed_path=str(self.program))
        self.assertEqual([], list(self.binary.get_local_icons().candidates(1024, Event())))
