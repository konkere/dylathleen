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
        self.assertEqual('https://appimage.github.io/editor/icon.png', snapshot.entries[0].icon)
        self.assertIsNone(snapshot.entries[0].screenshot)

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
