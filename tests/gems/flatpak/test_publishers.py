import gzip
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from dylathleen.api.abstract.controller import InventoryState, UpdateCheckStatus
from dylathleen.api.abstract.model import PackageStatus
from dylathleen.gems.flatpak.controller import FlatpakManager
from dylathleen.gems.flatpak.model import FlatpakApplication
from dylathleen.view.util.cache import DefaultMemoryCache
from dylathleen.view.util.disk import AsyncDiskCacheLoader
from dylathleen.view.util.translation import I18n


class FlatpakPublisherTest(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        for change in (patch.dict('os.environ', FLATPAK_USER_DIR=str(root)),
                       patch('dylathleen.api.abstract.model.CACHE_DIR', str(root / 'cache'))):
            change.start()
            self.addCleanup(change.stop)
        self.row = dict(id='org.example.Editor', name='Editor', origin='flathub', arch='x86_64',
                        installation='user', branch='stable', description='Installed description')
        self.installed = dict(self.row, ref='app/org.example.Editor/x86_64/stable', commit='abc123')
        active = root / self.installed['ref'] / 'abc123456'
        self.xml = active / 'files/share/app-info/xmls/org.example.Editor.xml.gz'
        self.xml.parent.mkdir(parents=True)
        (active.parent / 'active').symlink_to(active)
        self.context = Mock(i18n=I18n('ru', {}, 'en', {}))
        self.manager = FlatpakManager(self.context)
        self.cache = self.manager.api_cache = DefaultMemoryCache(-1)
        self.disk = AsyncDiskCacheLoader({FlatpakApplication: self.cache}, self.context.logger)
        self.get = self.context.http_client.get
        self.response = self.get.return_value.json
        self.response.return_value = dict(id=self.row['id'], developer_name='  API Team ', icon='/image.png',
                                          description='Remote description')

    def load(self, row, installed=True, online=True):
        app, worker = self.manager._map_to_model(row, installed, self.disk, internet=online)
        if worker:
            worker.join(5)
            self.assertFalse(worker.is_alive())
        self.assertEqual(PackageStatus.READY, app.status)
        return app

    def test_deployment_overrides_api_and_cache_across_language_changes(self):
        self.xml.write_bytes(gzip.compress(b'<components><component><id>org.example.Editor</id>'
                                           b'<developer><name>Studio</name><name xml:lang="ru">Local</name>'
                                           b'</developer></component></components>'))
        app = self.load(self.installed)
        self.assertEqual('Local', app.get_publisher())
        self.assertEqual('flathub', app.origin)
        self.assertFalse(app.is_trustable())
        self.assertEqual('Installed description', app.description)
        self.assertEqual('https://flathub.org/image.png', app.icon_url)
        self.assertEqual('API Team', self.cache.get(app.get_cache_key())['developer_name'])
        self.context.i18n.current_key = 'en'
        self.assertEqual('Studio', self.load(self.installed).get_publisher())
        self.assertEqual('Studio', self.load(dict(self.installed, origin='other')).get_publisher())
        self.cache.delete(app.get_cache_key())
        self.xml.write_bytes(b'broken')
        cached = self.load(self.installed, online=False)
        self.assertEqual('API Team', cached.get_publisher())
        self.assertEqual(app.icon_url, cached.icon_url)
        self.assertEqual(app.get_view_identity(), cached.get_view_identity())
        self.get.assert_called_once_with('https://flathub.org/api/v2/appstream/org.example.Editor', single_call=True)

    def test_old_disk_cache_then_offline_memory_does_not_block_normal_metadata_refresh(self):
        app = FlatpakApplication(**self.installed, installed=True)
        path = Path(app.get_disk_data_path())
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({'icon_url': 'old', 'description': 'Old description'}))
        old = self.load(self.installed, online=False)
        self.assertEqual('old', old.icon_url)
        self.assertIsNone(old.get_publisher())
        self.get.assert_not_called()
        self.assertEqual('API Team', self.load(self.installed).get_publisher())
        self.assertEqual('API Team', self.load(self.installed).get_publisher())
        self.assertEqual('API Team', json.loads(path.read_text())['developer_name'])
        self.get.assert_called_once()

    def test_catalogue_reuses_one_answer_including_missing_or_invalid_names(self):
        for value, expected in (('  Team  ', 'Team'), (None, None), ('  ', None), ('A\nB', None),
                                (dict(id='org.example'), None), ('x' * 257, None)):
            with self.subTest(value=value):
                self.get.reset_mock()
                self.response.return_value['developer_name'] = value
                first = self.load(self.row, installed=False)
                second = self.load(self.row, installed=False)
                self.assertEqual([expected, expected], [first.get_publisher(), second.get_publisher()])
                self.assertEqual(first.icon_url, second.icon_url)
                self.get.assert_called_once()
                self.cache.delete(first.get_cache_key())

    def test_no_remote_or_parent_fallback_for_unrelated_entries(self):
        self.assertEqual('API Team', self.load(self.installed).get_publisher())
        for delta in ({'origin': 'alternate'}, {'runtime': True}, {'partial': True}, {'update_component': True}):
            app = self.load(dict(self.installed, **delta))
            app.fill_cached_data({'developer_name': 'Wrong team'})
            self.assertIsNone(app.get_publisher())
        for delta in ({'commit': 'other'}, {'branch': 'beta'}, {'installation': 'system'}, {'arch': 'i386'}):
            self.assertIsNone(self.load(dict(self.installed, **delta), online=False).get_publisher())
        self.get.assert_called_once()
        self.response.return_value['id'] = 'org.example.Other'
        self.assertIsNone(self.load(self.row, installed=False).get_publisher())

    @patch('dylathleen.gems.flatpak.controller.deployments')
    def test_broken_metadata_does_not_fail_the_update_check(self, deployments):
        self.xml.write_bytes(b'not compressed')
        self.get.return_value = None
        cache = Path(FlatpakApplication(**self.installed, installed=True).get_disk_data_path())
        cache.parent.mkdir(parents=True)
        cache.write_text('{invalid')
        row = dict(self.installed, update=True, latest_version='2')
        deployments.return_value = [row], True, True
        result = self.manager.read_installed(self.disk, internet_available=True, wait_async_data=True)
        self.assertEqual(InventoryState.CHECKED, result.inventory_state)
        self.assertFalse(UpdateCheckStatus.from_inventory(result).incomplete)
        self.assertIsNone(result.installed[0].get_publisher())
        self.assertEqual(['org.example.Editor:stable:user'], [u.id for u in result.available_updates()])
