from pathlib import Path

from dylathleen.commons.config import YAMLConfigManager, save_yaml_atomically
from dylathleen.gems.snap import CONFIG_FILE


class SnapConfigManager(YAMLConfigManager):

    def __init__(self):
        super(SnapConfigManager, self).__init__(config_file_path=CONFIG_FILE)

    def get_default_config(self) -> dict:
        return {'install_channel': False, 'ignored_updates': []}

    def save_config(self, config_obj: dict):
        save_yaml_atomically(Path(self.file_path), config_obj)
