import os
import sys
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from PyQt5.QtWidgets import QApplication, QWidget

from dylathleen.commons import update_schedule
from dylathleen.stylesheet import read_user_themes
from dylathleen.view.core import profile
from dylathleen.view.core.config import CoreConfigManager
from dylathleen.view.qt.qt_utils import restore_preview_geometry, save_preview_geometry
from dylathleen.view.qt.thread import SaveTheme
from dylathleen.view.util import util


class PreviewProfileTest(TestCase):

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        directory = Path(stack.enter_context(TemporaryDirectory()))
        stack.enter_context(patch.object(profile, '_profile', profile.get_profile()))
        stack.enter_context(patch.dict(os.environ, {'XDG_CONFIG_HOME': str(directory / 'config'),
                                                    'XDG_CACHE_HOME': str(directory / 'cache'),
                                                    'XDG_DATA_HOME': str(directory / 'data')}))
        self.stable_path = directory / 'stable' / 'config.yml'
        stack.enter_context(patch('dylathleen.view.core.config.FILE_PATH', str(self.stable_path)))
        profile.activate_preview('0.7.4-1+preview1')
        self.preview = profile.get_profile()

    def test_preview_preferences_and_reset_leave_shared_data_alone(self):
        stable = CoreConfigManager(stable=True)
        config = stable.get_config()
        config['updates']['periodic_interval'] = 35
        stable.save_config(config)
        before = self.stable_path.read_bytes()
        shared = self.stable_path.with_name('launch.json')
        shared.write_text('{}')

        preview = CoreConfigManager()
        config = preview.get_config()
        config['updates']['periodic_interval'] = 10
        preview.save_config(config)
        SaveTheme('knight').run()
        self.assertEqual('knight', CoreConfigManager().get_config()['ui']['theme'])
        self.assertEqual(str(self.preview.config_dir / 'config.yml'), preview.file_path)
        with patch.object(update_schedule, 'system_minutes', return_value=None):
            self.assertEqual(35, update_schedule.current_minutes())

        self.preview.logs_dir.mkdir(parents=True)
        self.preview.themes_dir.mkdir(parents=True)
        theme = self.preview.themes_dir / 'custom.qss'
        theme.write_text('QWidget { color: black; }')
        self.assertEqual({str(theme): str(theme)}, read_user_themes())
        manager = Mock()
        util.clean_app_files([manager])
        manager.clear_data.assert_not_called()
        self.assertFalse(self.preview.config_dir.exists())
        self.assertFalse(self.preview.cache_dir.exists())
        self.assertTrue(self.preview.themes_dir.is_dir())
        self.assertEqual(before, self.stable_path.read_bytes())
        self.assertEqual('{}', shared.read_text())

    def test_geometry_persists_per_preview_window(self):
        self.qt = QApplication.instance() or QApplication(['test', '-platform', 'offscreen'])
        window = QWidget()
        window.setObjectName('manage_window')
        window.resize(515, 300)
        save_preview_geometry(window)

        reopened = QWidget()
        reopened.setObjectName('settings_window')
        self.assertFalse(restore_preview_geometry(reopened))
        reopened.setObjectName('manage_window')
        self.assertTrue(restore_preview_geometry(reopened))
        self.assertEqual(window.size(), reopened.size())

    def test_restart_executes_the_installed_preview_wrapper(self):
        arguments = ['/usr/bin/dylathleen-preview', '--offline']
        with patch.object(sys, 'argv', arguments), patch.object(util.subprocess, 'Popen') as launch, \
             patch.object(util.QCoreApplication, 'exit') as close:
            util.restart_app()
        launch.assert_called_once_with(arguments)
        close.assert_called_once_with()
