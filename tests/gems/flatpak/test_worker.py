from contextlib import redirect_stderr
from io import StringIO
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from requests.exceptions import ReadTimeout

from dylathleen.api.abstract.model import PackageStatus
from dylathleen.api.http import HttpClient
from dylathleen.gems.flatpak.model import FlatpakApplication
from dylathleen.gems.flatpak.worker import FlatpakAsyncDataLoader


class FlatpakAsyncDataLoaderTest(TestCase):

    def test_metadata_keeps_description_and_icon_without_classification(self):
        client = Mock()
        client.get.return_value.json.return_value = {
            'name': 'App', 'description': 'Description', 'icon': 'https://example.org/app.svg',
            'categories': ['Utility'],
        }
        app = FlatpakApplication(id='org.example.App', installed=True)
        manager = Mock()
        worker = FlatpakAsyncDataLoader(app, manager, SimpleNamespace(http_client=client, logger=Mock()), Mock())

        worker.run()

        self.assertEqual({'name': 'App', 'description': 'Description', 'icon_url': 'https://example.org/app.svg'},
                         app.get_data_to_cache())
        manager.cache_to_disk.assert_called_once()

    def test_metadata_timeout_keeps_installed_app_ready(self):
        logger = Mock()
        client = HttpClient(logger, sleep=0)
        app = FlatpakApplication(id='org.example.App', installed=True, description='Local description')
        manager = Mock()
        worker = FlatpakAsyncDataLoader(app, manager, SimpleNamespace(http_client=client, logger=logger),
                                        Mock())
        with patch.object(client.session, 'get', side_effect=ReadTimeout) as request, redirect_stderr(StringIO()) as stderr:
            worker.run()

        self.assertEqual(1, request.call_count)
        self.assertEqual('', stderr.getvalue())
        logger.warning.assert_called_once()
        self.assertEqual(PackageStatus.READY, app.status)
        self.assertEqual('Local description', app.description)
        manager.cache_to_disk.assert_not_called()
