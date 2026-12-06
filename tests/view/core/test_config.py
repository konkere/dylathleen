from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from dylathleen.commons.boot import CreateConfigFile
from dylathleen.view.core.config import CoreConfigManager


class CoreConfigMigrationTest(TestCase):
    def test_retired_backup_section_is_removed_by_startup_save(self):
        user_settings = {
            'locale': 'ru',
            'updates': {'periodic_interval': 45},
            'ui': {'tray': {'default_icon': '/custom/icon.svg'}},
            'extension': {'backup': 'keep'},
        }

        with TemporaryDirectory() as directory:
            path = Path(directory) / 'config.yml'
            with patch('dylathleen.view.core.config.FILE_PATH', str(path)):
                config = CoreConfigManager()

            for backup in ({'enabled': True, 'mode': 'only_one', 'remove_method': 'all'}, None, False):
                with self.subTest(backup=backup):
                    config.save_config(dict(user_settings, backup=backup))
                    original = path.read_bytes()

                    loaded = config.get_config()
                    self.assertNotIn('backup', loaded)
                    self.assertEqual(original, path.read_bytes())
                    self.assertEqual('ru', loaded['locale'])
                    self.assertEqual(45, loaded['updates']['periodic_interval'])
                    self.assertEqual('/custom/icon.svg', loaded['ui']['tray']['default_icon'])
                    self.assertEqual({'backup': 'keep'}, loaded['extension'])
                    self.assertTrue(loaded['boot']['load_apps'])

                    startup = CreateConfigFile(config, Mock(), '', {'task.checking_config': '',
                                                                    'task.checking_config.saving': ''}, Mock())
                    startup.run()
                    self.assertEqual(loaded, config.read_config())
                    migrated = path.read_bytes()
                    startup.run()
                    self.assertEqual(migrated, path.read_bytes())
