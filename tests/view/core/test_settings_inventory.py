from unittest import TestCase
from unittest.mock import Mock, patch

from dylathleen.api.abstract.view import FormComponent
from dylathleen.context import generate_i18n
from dylathleen.view.core.config import CoreConfigManager
from dylathleen.view.core.settings import GenericSettingsManager
from dylathleen.view.util import resource


class SettingsInventoryTest(TestCase):
    @patch('dylathleen.view.core.settings.system_minutes', return_value=None)
    def test_settings_preserve_translated_capitalization(self, _):
        config = CoreConfigManager()
        data = dict(config.get_default_config(), locale='de')
        context = Mock(i18n=generate_i18n(data, resource.get_path('locale')))
        context.file_downloader.list_available_multithreaded_clients.return_value = []
        manager = GenericSettingsManager(context, [], [], config)
        manager.preview = False
        with patch.object(config, 'get_config', return_value=data):
            fields = {field.id: field for tab in manager.get_settings().tabs
                      for form in tab.get_content().components if isinstance(form, FormComponent)
                      for field in form.components}
        for field, key in (('store_pwd', 'core.config.store_password'),
                           ('sys_notify', 'core.config.system.notifications'),
                           ('up_icon', 'core.config.ui.tray.updates_icon')):
            with self.subTest(field=field):
                self.assertEqual(context.i18n[key], fields[field].label)
                self.assertEqual(context.i18n[key + '.tip'], fields[field].tooltip)

    @patch('dylathleen.view.core.settings.system_minutes', return_value=None)
    def test_existing_fields_and_shared_timer_restrictions(self, _):
        config = CoreConfigManager()
        data = config.get_default_config()
        data['locale'] = 'en'
        context = Mock(i18n=generate_i18n(data, resource.get_path('locale')))
        context.file_downloader.list_available_multithreaded_clients.return_value = []
        manager = GenericSettingsManager(context, [], [], config)
        required = {'locale', 'store_pwd', 'sys_notify', 'boot.load_apps', 'updates_interval',
                    'hdpi', 'auto_scale', 'scalef', 'down_icons', 'table_max', 'down_mthread',
                    'mthread_client', 'download.check_ssl', 'trim_after_upgrade', 'dep_check',
                    'data_exp', 'icon_exp'}
        with patch.object(CoreConfigManager, 'get_config', return_value=data):
            for manager.preview in (True, False):
                fields = {field.id: field for tab in manager.get_settings().tabs
                          for form in tab.get_content().components if isinstance(form, FormComponent)
                          for field in form.components}
                self.assertTrue(required.issubset(fields))
                self.assertEqual(manager.preview, fields['updates_interval'].read_only)
                for key in ('def_icon', 'up_icon'):
                    self.assertEqual(not manager.preview, key in fields)
                scale = fields['scalef']
                self.assertEqual((100, 400, 5), (scale.min, scale.max, scale.step))
