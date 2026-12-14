from logging import getLogger
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from PyQt5.QtGui import QFontDatabase, QPalette
from PyQt5.QtWidgets import QApplication

from dylathleen.commons.boot import CreateConfigFile
from dylathleen.context import apply_font, apply_style_sheet, set_theme
from dylathleen.stylesheet import DEFAULT_THEME, WORKSPACE_PALETTES, workspace_theme_key
from dylathleen.view.core.config import CoreConfigManager
from dylathleen.view.util import resource


class ThemeTest(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(['test', '-platform', 'offscreen'])

    def setUp(self):
        self.addCleanup(apply_style_sheet, self.app, self.app.styleSheet())
        self.addCleanup(self.app.setPalette, self.app.palette())
        self.addCleanup(self.app.setFont, self.app.font())
        self.addCleanup(self.app.setProperty, 'system_font', self.app.property('system_font'))

    def test_only_bundled_themes_are_migrated(self):
        self.assertEqual('workspace-light', CoreConfigManager().get_default_config()['ui']['theme'])
        self.assertEqual({'workspace-light', 'workspace-dark', 'workspace-dracula'}, set(WORKSPACE_PALETTES))
        for name in ('light', 'dark', 'knight', 'darcula', 'sublime', 'dracula', *WORKSPACE_PALETTES):
            expected = ('workspace-dracula' if 'dracula' in name else
                        'workspace-light' if 'light' in name else 'workspace-dark')
            self.assertEqual(expected, workspace_theme_key(name))
            self.assertEqual(expected, workspace_theme_key(resource.get_path(f'style/{name}/{name}.qss')))
        for unknown in (None, '', {}, 'unknown', '/home/test/themes/knight.qss', '../dark/dark.qss'):
            self.assertEqual(DEFAULT_THEME, workspace_theme_key(unknown))

    def test_startup_migrates_without_opening_or_modifying_user_files(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            theme = directory / 'custom.qss'
            files = {theme: 'QWidget { color: #abc123; }', theme.with_suffix('.meta'): 'root_theme=knight',
                     theme.with_suffix('.vars'): 'color=#abc123'}
            for path, data in files.items():
                path.write_text(data)
            with patch('dylathleen.view.core.config.FILE_PATH', str(directory / 'config.yml')):
                manager = CoreConfigManager()
            manager.save_config({'ui': {'theme': str(theme), 'system_theme': True, 'qt_style': 'windows',
                                        'font_family': 'Missing', 'font_size': 12, 'scale_factor': 1.5}})
            task = CreateConfigFile(manager, Mock(), '', {'task.checking_config': '',
                                                          'task.checking_config.saving': ''}, Mock())
            with patch('os.scandir', side_effect=AssertionError('theme discovery')), \
                    patch('builtins.open', wraps=open) as opened:
                task.run()
                set_theme(str(theme), self.app, getLogger(__name__))
                self.assertFalse(any(Path(call.args[0]) in files for call in opened.call_args_list))
            ui = manager.read_config()['ui']
            self.assertEqual(DEFAULT_THEME, ui['theme'])
            self.assertNotIn('system_theme', ui)
            self.assertNotIn('qt_style', ui)
            self.assertEqual(('Missing', 12, 1.5), (ui['font_family'], ui['font_size'], ui['scale_factor']))
            self.assertNotIn('abc123', self.app.styleSheet())
            self.assertEqual(files, {path: path.read_text() for path in files})

    def test_fonts_are_independent_of_theme_and_can_be_reset(self):
        self.app.setProperty('system_font', None)
        default = self.app.font()
        family = next(f for f in QFontDatabase().families() if f != default.family())
        apply_font(self.app, family, 13)
        for key, colors in WORKSPACE_PALETTES.items():
            set_theme(key, self.app, getLogger(__name__))
            self.assertEqual(family, self.app.font().family())
            self.assertEqual(13, self.app.font().pointSize())
            for role, name in ((QPalette.Window, 'background'), (QPalette.Base, 'surface'),
                               (QPalette.Text, 'text'), (QPalette.Link, 'accent')):
                self.assertEqual(colors[name], self.app.palette().color(role).name())
        apply_font(self.app, 'Not an installed family', 14)
        self.assertEqual(default.family(), self.app.font().family())
        self.assertEqual(14, self.app.font().pointSize())
        apply_font(self.app, family, -1)
        self.assertEqual(default.pointSizeF(), self.app.font().pointSizeF())
        apply_font(self.app)
        self.assertEqual(default, self.app.font())
