import json
import logging
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch

import requests

from dylathleen.api.abstract.model import UpdateIssue
from dylathleen.commons.desktop_entry import DesktopCatalogue
from dylathleen.gems.bin.controller import BinManager
from dylathleen.gems.bin.descriptions import Descriptions
from dylathleen.gems.bin.model import BinApplication


class Labels(dict):
    current_key = 'ru_RU'

    def __missing__(self, key):
        return key


def response(payload=None, status=200, **headers):
    result = MagicMock(status_code=status, headers=headers)
    result.__enter__.return_value = result
    result.iter_content.return_value = [json.dumps(payload).encode()]
    return result


class DescriptionTest(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.manager = BinManager(SimpleNamespace(i18n=Labels(), logger=logging.getLogger(__name__)))
        self.manager.check_cache = self.root / 'checks'
        self.manager.descriptions.directory = self.root / 'descriptions'
        self.addCleanup(self.manager.descriptions.pool.shutdown)
        get = patch.object(requests.Session, 'get')
        self.get = get.start()
        self.addCleanup(get.stop)

    def app(self, url='https://github.com/org/tool', **entry):
        return BinApplication('/usr/bin/true', {'url': url, **entry}, False, Labels())

    def fill(self, *apps, online=True):
        # Reopen the disk cache in a separate worker pool for every inventory.
        service = Descriptions(self.root / 'descriptions')
        with service.pool:
            service.fill(apps, online)
        self.assertFalse(any(app.description_pending for app in apps))

    def test_local_description_then_unique_localized_launcher_then_base_comment(self):
        entry = self.root / 'tool.desktop'
        entry.write_text('[Desktop Entry]\nType=Application\nName=Tool\nExec=/usr/bin/true\n'
                         'Comment=Base comment\nComment[ru]=Описание\\sпрограммы\n')
        native, localized, base = self.app(description='  Own text '), self.app(), self.app()
        base.i18n.current_key = 'de'
        for app in native, localized, base:
            self.manager.launcher.populate(app, DesktopCatalogue(roots=[self.root]), {}, managed_path=app.path)
        self.fill(native, localized, base)
        self.assertEqual('Own text', native.description)
        self.assertEqual('Описание программы', localized.description)
        self.assertEqual('Base comment', base.description)
        (self.root / 'other.desktop').write_bytes(entry.read_bytes())
        ambiguous = self.app()
        self.manager.launcher.populate(ambiguous, DesktopCatalogue(roots=[self.root]), {}, managed_path=ambiguous.path)
        self.fill(ambiguous, online=False)
        self.assertFalse(ambiguous.description)
        self.get.assert_not_called()

    def test_only_confirmed_sources_and_correct_endpoints(self):
        self.fill(*(self.app(url) for url in (None, '', 'tool', 'https://other.org/org/tool',
                  'https://github.com@localhost/org/tool', 'https://github.com/org/tool/tree/main',
                  'https://gitlab.com/group/subgroup/tool', 'http://github.com/org/tool')))
        self.get.assert_not_called()
        for host, suffix, endpoint, field in (
                ('github.com', 'releases/tag/v1', 'https://api.github.com/repos/org/tool', 'full_name'),
                ('codeberg.org', 'releases/tag/v1', 'https://codeberg.org/api/v1/repos/org/tool', 'full_name'),
                ('gitlab.com', '-/releases/v1', 'https://gitlab.com/api/v4/projects/org%2Ftool', 'path_with_namespace')):
            with self.subTest(host=host):
                self.get.return_value = response({field: 'org/tool', 'description': '  Project\nsummary '})
                app = self.app(f'https://{host}/org/tool/{suffix}', version='v1')
                self.fill(app)
                self.assertEqual('Project summary', app.description)
                self.assertEqual(endpoint, self.get.call_args.args[0])
                self.assertFalse(self.get.call_args.kwargs['allow_redirects'])
        self.assertEqual(3, self.get.call_count)

    def test_nonblocking_shared_request_disk_cache_version_change_and_offline(self):
        started, release = Event(), Event()

        def delayed(*args, **kwargs):
            started.set()
            release.wait(5)
            return response({'full_name': 'org/tool', 'description': 'Summary'})

        self.get.side_effect = delayed
        first, second = self.app(), self.app(version='v2')
        service = self.manager.descriptions
        with service.pool:
            try:
                service.fill([first], True)
                self.assertTrue(started.wait(2))
                service.fill([second], True)
                self.assertTrue(first.description_pending and second.description_pending)
            finally:
                release.set()
        third, offline, changed = self.app(version='v3'), self.app(), self.app('github.com/org/other')
        self.fill(third)
        self.fill(offline, changed, online=False)
        self.assertFalse(changed.description)
        self.assertTrue(all(app.description == 'Summary' for app in (first, second, third, offline)))
        self.get.assert_called_once()

    def test_negative_cache_and_retry_preserve_stale_description(self):
        self.get.side_effect = [response({'full_name': 'org/tool', 'description': None}),
                                response({'full_name': 'org/tool', 'description': 'Text'}), requests.Timeout()]
        with patch('dylathleen.gems.bin.descriptions.time', return_value=100) as now:
            empty = self.app()
            self.fill(empty)
            self.fill(self.app())
            self.get.assert_called_once()
            self.assertFalse(empty.description)
            now.return_value += Descriptions.EMPTY + 1
            self.fill(self.app())
            now.return_value += Descriptions.POSITIVE + 1
            stale = self.app()
            self.fill(stale)
            self.fill(self.app())
            self.assertEqual(3, self.get.call_count)
            self.assertEqual('Text', stale.description)
            self.assertIsNone(stale.update_issue)

    def test_rate_limit_blocks_other_projects_on_same_host_until_reset(self):
        self.get.side_effect = [response(status=403, **{'X-RateLimit-Remaining': '0', 'X-RateLimit-Reset': '4000'}),
                                response({'full_name': 'org/other', 'description': 'Back'})]
        with patch('dylathleen.gems.bin.descriptions.time', return_value=100) as now:
            self.fill(self.app())
            other = self.app('github.com/org/other')
            self.fill(other)
            self.get.assert_called_once()
            now.return_value = 4001
            self.fill(other)
            self.assertEqual('Back', other.description)

    def test_unrelated_project_or_failure_does_not_change_update_state(self):
        for index, result in enumerate((response({'full_name': 'other/tool', 'description': 'Wrong'}),
                                        response(status=302), response(status=500), response(status=429))):
            self.get.return_value = result
            app = self.app(f'github.com/org/tool{index}')
            app.update, app.latest_version = True, 'new'
            self.fill(app)
            self.assertFalse(app.description)
            self.assertTrue(app.update)
            self.assertIsNone(app.update_issue)
            self.assertEqual('new', app.latest_version)

    def test_inventory_preserves_scope_pin_and_diagnostics_without_registry_changes(self):
        snapshot = {'bins': {'/opt/a': {'description': 'A', 'pinned': True}, '/opt/b': {'summary': 'B'}},
                    'stale': ['bin:/opt/b']}
        original = json.dumps(snapshot)
        with patch('dylathleen.gems.bin.controller.backend.refresh', return_value=(snapshot, None)), \
                patch.object(self.manager, '_read', return_value={}):
            pinned, failed = self.manager.read_installed(None, -1, False, None, True).installed
        self.assertEqual(('A', 'B'), (pinned.description, failed.description))
        self.assertEqual(UpdateIssue.PINNED, pinned.update_issue)
        self.assertEqual(UpdateIssue.ERROR, failed.update_issue)
        self.assertEqual('bin.scope.system', self.manager.get_info(pinned)['scope'])
        self.assertEqual('bin.pinned', self.manager.get_info(pinned)['updates'])
        self.assertEqual('bin.check_failed', self.manager.get_info(failed)['update_error'])
        self.assertIn('bin.pinned', pinned.get_name_tooltip())
        self.assertIn('bin.scope.system', self.manager.list_warnings(True)[0])
        self.assertEqual(original, json.dumps(snapshot))
        self.get.assert_not_called()

    def test_background_update_check_never_loads_descriptions(self):
        with patch.object(self.manager, '_read', return_value={}):
            self.manager.list_updates_from_snapshot(True, {'bins': {'/opt/a': {'url': 'github.com/org/tool'}}})
        self.get.assert_not_called()
