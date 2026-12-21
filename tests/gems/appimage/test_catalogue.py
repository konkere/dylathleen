import json
import sqlite3
from http import HTTPStatus
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from dylathleen.gems.appimage.catalogue import AppImageHub, CatalogueEntry, CatalogueIndex, CatalogueSnapshot
from dylathleen.gems.appimage.transport import SourceError


class CatalogueTest(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.index = CatalogueIndex(Path(directory.name) / 'catalogue.sqlite')
        self.adapter = Mock(id='appimagehub')
        self.adapter.fetch.return_value = CatalogueSnapshot(
            (CatalogueEntry('first', 'Редактор', 'Text editor', 'owner/editor'),), 'a', '"first"')

    def test_feed_preserves_provenance_and_distinct_publishers(self):
        def item(repo, download=None):
            return {'name': 'Editor', 'icons': ['editor/icon.png'], 'screenshots': ['https://elsewhere.example/img.png'],
                    'links': [{'type': 'GitHub', 'url': repo}, {'type': 'Download', 'url': download}]}

        feed = {'version': 1, 'items': [
            item('First/Editor'), item('FIRST/Editor'), item('Second/Editor'),
            item('Third/Editor', 'https://github.com/Another/Editor/releases/latest'),
        ]}
        snapshot = AppImageHub.parse(json.dumps(feed).encode(), None)
        self.assertEqual(['first/editor', 'second/editor', None], [p.repository for p in snapshot.entries])
        self.assertEqual('https://appimage.github.io/database/editor/icon.png', snapshot.entries[0].icon)
        self.assertIsNone(snapshot.entries[0].screenshot)

    def test_icon_base_is_applied_once_and_only_to_relative_icons(self):
        host = 'https://appimage.github.io/'
        for value, expected in (
                ('demo/icons/a.svg', 'database/demo/icons/a.svg'),
                ('./demo/icons/a.svg', 'database/demo/icons/a.svg'),
                ('database/demo/icon.png', 'database/demo/icon.png'),
                ('/database/demo/icon.png', 'database/demo/icon.png'),
                ('/assets/logo.png', 'assets/logo.png'),
                (host + 'assets/logo.png?size=64', 'assets/logo.png?size=64'),
                ('fre:ac/icons/a b.png', 'database/fre:ac/icons/a%20b.png')):
            with self.subTest(value=value):
                entry = AppImageHub._entry({'name': 'demo', 'icons': [value],
                                            'screenshots': ['demo/screenshot.png']})
                self.assertEqual(host + expected, entry.icon)
                self.assertEqual(host + 'demo/screenshot.png', entry.screenshot)

    def test_media_rejects_foreign_or_invalid_urls_and_tries_next_link(self):
        invalid = ['https://[bad', '//other.example/a', 'https://user@appimage.github.io/a',
                   'http://appimage.github.io/a', 'https://appimage.github.io:8080/a', 'file:///a']
        icons = invalid + ['../a.png', '%2e%2e/a.png', 'a\\b.png', '']
        entry = AppImageHub._entry({'name': 'demo', 'icons': icons, 'screenshots': invalid})
        self.assertIsNone(entry.icon)
        self.assertIsNone(entry.screenshot)
        entry = AppImageHub._entry({'name': 'demo', 'icons': icons + ['logo.svg'],
                                    'screenshots': invalid + ['https://appimage.github.io/shot.jpg']})
        self.assertEqual('https://appimage.github.io/database/logo.svg', entry.icon)
        self.assertEqual('https://appimage.github.io/shot.jpg', entry.screenshot)

    def test_legacy_snapshot_reparsed_even_when_fresh_and_etag_unchanged(self):
        feed = json.dumps({'version': 1, 'items': [{'name': 'Demo', 'icons': ['Demo/icons/demo.png'],
                                                    'screenshots': ['Demo/screenshot.png']}]}).encode()
        etag = '"same"'
        snapshot = AppImageHub.parse(feed, etag)
        entry, = snapshot.entries
        self.adapter.fetch.return_value = snapshot
        self.index.refresh(self.adapter, 0)
        old_icon = 'https://appimage.github.io/Demo/icons/demo.png'
        with sqlite3.connect(self.index.path) as db:
            db.execute('DROP TABLE snapshot_parsers')
            db.execute('UPDATE entries SET icon=?', (old_icon,))
        first = self.index.snapshot_info(AppImageHub.id)
        adapter = AppImageHub()
        with patch.object(adapter, 'fetch', side_effect=[SourceError('offline'), None, snapshot, None]) as fetch:
            for force in (False, True):
                with self.assertRaises(SourceError):
                    self.index.refresh(adapter, 3600, force=force)
                fetch.assert_called_with(None)
                self.assertEqual(first, self.index.snapshot_info(adapter.id))
                self.assertEqual(old_icon, self.index.search('demo')[0].icon)
            self.assertTrue(self.index.refresh(adapter, 3600))
            fetch.assert_called_with(None)
            self.assertEqual((entry,), self.index.search('demo'))
            self.assertEqual('https://appimage.github.io/database/Demo/icons/demo.png', entry.icon)
            self.assertFalse(self.index.refresh(adapter, 3600))
            self.assertEqual(3, fetch.call_count)
            self.assertFalse(self.index.refresh(adapter, 0))
            fetch.assert_called_with(etag)

    def test_legacy_client_can_replace_a_snapshot_and_invalidates_its_parser_marker(self):
        self.index.refresh(self.adapter, 0)
        revision, etag, checked, received = self.index.snapshot_info(self.adapter.id)
        with sqlite3.connect(self.index.path) as db:
            db.execute('INSERT OR REPLACE INTO snapshots VALUES (?, ?, ?, ?, ?)',
                       (self.adapter.id, revision, etag, checked, received + 1))
            db.execute("UPDATE entries SET icon='https://appimage.github.io/old.png'")
        self.adapter.fetch.reset_mock()
        self.assertTrue(self.index.refresh(self.adapter, 3600))
        self.adapter.fetch.assert_called_once_with(None)
        self.assertEqual(self.adapter.fetch.return_value.entries, self.index.search('editor'))

    def test_last_good_snapshot_survives_failed_fetch_and_failed_commit(self):
        self.assertTrue(self.index.refresh(self.adapter, max_age=60))
        first = self.index.snapshot_info('appimagehub')
        self.assertFalse(self.index.refresh(self.adapter, max_age=60))
        self.adapter.fetch.assert_called_once_with(None)
        self.adapter.fetch.side_effect = SourceError('bad response')
        with self.assertRaises(SourceError):
            self.index.refresh(self.adapter, 60, force=True)
        self.assertEqual(first, self.index.snapshot_info('appimagehub'))
        self.assertEqual('Редактор', self.index.search('РЕДАКТОР')[0].name)
        self.assertEqual((), self.index.search("%' OR 1=1--"))

        entry = CatalogueEntry('same', 'New', 'desc')
        self.adapter.fetch.side_effect = None
        self.adapter.fetch.return_value = CatalogueSnapshot((entry, entry), 'b')
        with self.assertRaises(sqlite3.IntegrityError):
            self.index.refresh(self.adapter, 60, force=True)
        self.assertEqual(first, self.index.snapshot_info('appimagehub'))

    def test_conditional_request_and_corrupt_local_database(self):
        self.index.refresh(self.adapter, 60)
        first = self.index.snapshot_info('appimagehub')
        self.adapter.fetch.return_value = None
        self.assertFalse(self.index.refresh(self.adapter, 0))
        self.adapter.fetch.assert_called_with('"first"')
        second = self.index.snapshot_info('appimagehub')
        self.assertEqual(first[3], second[3])
        self.assertGreaterEqual(second[2], first[2])

        self.index.path.write_bytes(b'not sqlite')
        self.assertEqual((), self.index.search('editor'))
        with self.assertRaises(SourceError):
            self.index.refresh(self.adapter, 60)
        self.adapter.fetch.return_value = CatalogueSnapshot((CatalogueEntry('b', 'New', ''),), 'b')
        self.assertTrue(self.index.refresh(self.adapter, 60))
        self.adapter.fetch.assert_called_with(None)
        self.assertEqual('New', self.index.search('new')[0].name)

    def test_adapter_rejects_malformed_and_empty_feed(self):
        response = Mock(status_code=HTTPStatus.OK, headers={})
        for payload in (b'!', b'{"version":1,"items":[]}', b'{"version":2,"items":[{"name":"Editor"}]}'):
            with self.subTest(payload=payload), patch('dylathleen.gems.appimage.catalogue.request') as request:
                response.iter_content.return_value = [payload]
                request.return_value.__enter__.return_value = response
                with self.assertRaises(SourceError):
                    AppImageHub().fetch('"etag"')
                self.assertEqual({'If-None-Match': '"etag"'}, request.call_args.kwargs['headers'])

    def test_updates_one_adapter_and_keeps_other_snapshot(self):
        self.index.refresh(self.adapter, 60)
        other = Mock(id='another')
        other.fetch.return_value = CatalogueSnapshot((CatalogueEntry('first', 'Another editor', ''),), 'b')
        self.index.refresh(other, 60)
        self.adapter.fetch.return_value = CatalogueSnapshot((CatalogueEntry('new', 'New editor', ''),), 'c')
        self.index.refresh(self.adapter, 0)
        self.assertEqual(['Another editor', 'New editor'], [p.name for p in self.index.search('editor')])

    def test_index_deduplicates_known_publishers_across_adapters_before_applying_limit(self):
        self.index.refresh(self.adapter, 60)
        other = Mock(id='other')
        other.fetch.return_value = CatalogueSnapshot((
            CatalogueEntry('copy', 'редактор', 'Text editor', 'owner/editor'),
            CatalogueEntry('fork', 'редактор', 'Text editor', 'other/editor'),
        ), 'b')
        self.index.refresh(other, 60)

        matches = self.index.search('editor', limit=2)
        self.assertEqual(['owner/editor', 'other/editor'], [entry.repository for entry in matches])
        self.assertEqual('first', matches[0].entry_id)
