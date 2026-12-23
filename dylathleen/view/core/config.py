from pathlib import Path

from dylathleen.api.paths import CONFIG_DIR
from dylathleen.stylesheet import DEFAULT_THEME, workspace_theme_key
from dylathleen.commons.config import YAMLConfigManager, save_yaml_atomically
from dylathleen.commons.update_schedule import DEFAULT_MINUTES, valid_minutes
from dylathleen.view.core.profile import get_profile

FILE_PATH = f'{CONFIG_DIR}/config.yml'


class CoreConfigManager(YAMLConfigManager):

    def __init__(self, *, stable=False):
        profile = get_profile()
        file_path = profile.config_dir / 'config.yml' if profile.preview and not stable else FILE_PATH
        super(CoreConfigManager, self).__init__(config_file_path=str(file_path))

    @staticmethod
    def merge_config(base_config: dict, current_config: dict):
        # The retired backup section must not be carried into saved settings.
        current_config = current_config.copy()
        current_config.pop('backup', None)
        YAMLConfigManager.merge_config(base_config, current_config)
        background = base_config.get('background')
        if not isinstance(background, dict):
            background = base_config['background'] = {}
        for key in ('tray', 'icons'):
            background[key] = background.get(key) is True
        if type(background.get('updates')) is not bool and background.get('updates') != 'legacy':
            background['updates'] = False
        ui = base_config['ui']
        ui['theme'] = workspace_theme_key(ui.get('theme'))
        ui.pop('system_theme', None)
        ui.pop('qt_style', None)

    def save_config(self, config_obj):
        save_yaml_atomically(Path(self.file_path), config_obj)

    def local_update_interval(self):
        minutes = self.get_config()['updates'].get('periodic_interval')
        return minutes if valid_minutes(minutes) else DEFAULT_MINUTES

    def get_default_config(self) -> dict:
        return {
            'gems': None,
            'memory_cache': {
                'data_expiration': 60 * 60,
                'icon_expiration': 60 * 5
            },
            'locale': None,
            'background': {'tray': False, 'icons': True, 'updates': 'legacy'},
            'updates': {
                'periodic_interval': DEFAULT_MINUTES,
            },
            'system': {
                'notifications': True,
                'single_dependency_checking': False
            },
            'ui': {
                'table': {
                    'max_displayed': 50
                },
                'tray': {
                    'default_icon': None,
                    'updates_icon': None
                },
                'hdpi': True,
                "auto_scale": False,
                "scale_factor": 1.0,
                'theme': DEFAULT_THEME,
                'font_family': None,
                'font_style': None,
                'font_size': None,  # points, independent of the Qt scale factor

            },
            'download': {
                'multithreaded': False,
                'multithreaded_client': None,
                'icons': True,
                'check_ssl': True
            },
            'store_root_password': False,
            'disk': {
                'trim': {
                    'after_upgrade': False
                }
            },
            'boot': {
                'load_apps': True
            }
        }
