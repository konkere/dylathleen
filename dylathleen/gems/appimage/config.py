from pathlib import Path

from dylathleen.commons.config import YAMLConfigManager, save_yaml_atomically
from dylathleen.gems.appimage import CONFIG_FILE

CATALOGUE_TTL_SECONDS = 60 * 60


class AppImageConfigManager(YAMLConfigManager):

    def __init__(self):
        super().__init__(config_file_path=CONFIG_FILE)

    def get_default_config(self) -> dict:
        return {'installation_dir': None}

    def installation_root(self, default):
        configured = self.get_config().get('installation_dir')
        if not configured:
            return Path(default)
        path = Path(configured)
        if not path.is_absolute() or '..' in path.parts or path.is_symlink():
            raise ValueError('Invalid configured AppImage directory')
        return path

    def save_config(self, config_obj):
        save_yaml_atomically(Path(self.file_path), config_obj)
