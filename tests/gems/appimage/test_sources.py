import json
import struct
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from dylathleen.gems.appimage import artifact
from dylathleen.gems.appimage.sources import (Artifact, GithubReleases, HttpsSource, UpdateSource, asset_mask,
                                              github_update_release, matching_assets)
from dylathleen.gems.appimage.transport import SourceError, request


def image_bytes(machine=62):
    payload = bytearray(64)
    payload[:11] = b'\x7fELF\x02\x01\x01\0AI\x02'
    struct.pack_into('<HHI', payload, 16, 3, machine, 1)
    struct.pack_into('<H', payload, 52, 64)
    return bytes(payload) + b'payload'


def response(status=200, data=None, headers=None):
    res = Mock(status_code=status, headers=headers or {})
    res.iter_content.return_value = iter([json.dumps(data).encode()])
    return res


def github_release(tag, release_id=1, prerelease=False, names=None, repository='owner/demo'):
    files = []
    for idx, name in enumerate(names or [f'Demo-{tag}-x86_64.AppImage']):
        url = f'https://github.com/{repository}/releases/download/{tag}/{name}'
        files.append(dict(id=release_id * 10 + idx, name=name, browser_download_url=url, state='uploaded',
                          digest='sha256:' + 'a' * 64, size=100))
    return dict(id=release_id, tag_name=tag, published_at=f'2026-11-{release_id:02}T00:00:00Z',
                prerelease=prerelease, draft=False, assets=files)


class SourcesTest(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.resolver = GithubReleases(self.root)
        self.source = UpdateSource('github_releases', 'owner/demo', repository_id=7)
        self.identity = {'id': 7, 'full_name': 'Owner/Demo'}

    def setup_responses(self, *responses):
        calls = patch('dylathleen.gems.appimage.sources.request')
        mock = calls.start()
        self.addCleanup(calls.stop)
        mock.side_effect = [self.context_for(res) for res in responses]
        return mock

    @staticmethod
    def context_for(value):
        context = Mock()
        context.__enter__ = Mock(return_value=value)
        context.__exit__ = Mock(return_value=False)
        return context

    def test_description_uses_the_validated_identity_without_additional_requests(self):
        mock = self.setup_responses(response(data={**self.identity, 'description': '  An editor  '}),
                                    response(data=[github_release('v1')]))
        self.assertIsNone(self.resolver.releases(self.source, online=False).description)
        mock.assert_not_called()
        for online in (True, True, False):
            self.assertEqual('An editor', self.resolver.releases(self.source, online=online).description)
        for source in (UpdateSource('github_releases', 'owner/demo', repository_id=9),
                       UpdateSource('github_releases', 'another/demo', repository_id=7)):
            self.assertIsNone(self.resolver.releases(source, online=False).description)
        self.assertEqual(2, mock.call_count)

    def test_empty_project_summary_is_cached_with_the_release(self):
        mock = self.setup_responses(response(data={**self.identity, 'description': None}),
                                    response(data=[github_release('v1')]))
        for online in (True, True, False):
            result = self.resolver.releases(self.source, online=online)
            self.assertIsNone(result.description)
            self.assertEqual('v1', result.releases[0].tag)
        self.assertEqual(2, mock.call_count)

    def test_cache_offline_and_separate_channels(self):
        mock = self.setup_responses(response(data=self.identity, headers={'ETag': '"repo"'}),
                                    response(data=[github_release('v1'), github_release('v2-beta', 2, True)],
                                             headers={'ETag': '"releases"'}),
                                    response(304), response(304))
        with patch.dict('os.environ', {'DYLATHLEEN_GITHUB_TOKEN': 'test-secret'}):
            first = self.resolver.releases(self.source, online=True)
            self.assertTrue(first.fresh)
            self.assertEqual(['v1'], [r.tag for r in first.releases])
            self.assertEqual(7, first.repository_id)
            self.assertEqual('Bearer test-secret', mock.call_args.kwargs['headers']['Authorization'])
            self.assertEqual({'api.github.com'}, mock.call_args.kwargs['hosts'])
            self.assertIn('/repositories/7/', mock.call_args.args[0])
            pre = UpdateSource('github_releases', self.source.location, 'prerelease', repository_id=7)
            self.assertEqual(['v2-beta'], [r.tag for r in self.resolver.releases(pre, online=True).releases])
            self.assertEqual(2, mock.call_count)
            offline = self.resolver.releases(self.source, online=False)
            self.assertFalse(offline.fresh)
            self.assertEqual('v1', offline.releases[0].tag)
            self.resolver.releases(self.source, online=True, force=True)
            self.assertEqual(['"repo"', '"releases"'],
                             [call.kwargs['headers']['If-None-Match'] for call in mock.call_args_list[2:]])

    def test_update_pages_stop_before_variant_filter_and_share_history_cache(self):
        more = {'Link': '<next>; rel="next"'}
        first = [github_release('sdk', 5, names=['sdk.zip']), github_release('beta', 4, True),
                 github_release('arm', 3, names=['Demo-arm64.AppImage'])]
        second = [github_release('v1'), github_release('v2', 2, names=['Changed.AppImage'])]
        mock = self.setup_responses(response(data=self.identity), response(data=first, headers=more),
                                    response(data=second, headers=more), response(data=[]))
        source = UpdateSource('github_releases', 'owner/demo', asset_glob='Demo-*.AppImage', repository_id=7)
        result = self.resolver.releases(source, online=True, for_update=True)
        self.assertTrue(result.fresh)
        release = github_update_release(result.releases)
        self.assertEqual('v2', release.tag)
        self.assertFalse(matching_assets(release, source))
        self.assertEqual(3, mock.call_count)
        self.assertTrue(mock.call_args.args[0].endswith('releases?per_page=30&page=2'))
        self.resolver.releases(source, online=True, history=True)
        self.assertEqual(4, mock.call_count)
        self.assertTrue(mock.call_args.args[0].endswith('page=3'))
        self.assertEqual(result, self.resolver.releases(source, online=True, for_update=True))
        self.assertEqual(4, mock.call_count)

    def test_update_stops_at_four_pages_even_with_next_link(self):
        pages = [response(data=[github_release('tools', i, names=['tools.zip'])], headers={'Link': 'rel="next"'})
                 for i in range(1, 5)]
        mock = self.setup_responses(response(data=self.identity), *pages)
        result = self.resolver.releases(self.source, online=True, for_update=True)
        self.assertTrue(result.fresh)
        self.assertIsNone(github_update_release(result.releases))
        self.assertEqual(5, mock.call_count)
        self.assertTrue(mock.call_args.args[0].endswith('releases?per_page=30&page=4'))

    def test_failed_next_page_preserves_the_complete_snapshot(self):
        first = response(data=[github_release('tools', 2, names=['tools.zip'])], headers={'Link': 'rel="next"'})
        self.setup_responses(response(data=self.identity), response(data=[github_release('v1')]),
                             response(data=self.identity), first, response(503))
        initial = self.resolver.releases(self.source, online=True, for_update=True)
        failed = self.resolver.releases(self.source, online=True, for_update=True, force=True)
        self.assertFalse(failed.fresh)
        self.assertEqual('source_unavailable', failed.problem)
        self.assertEqual(initial.releases, failed.releases)
        self.assertEqual(initial.releases, self.resolver.releases(self.source, online=False).releases)

    def test_update_does_not_skip_incomplete_or_untrusted_appimages(self):
        for invalid in ({'state': 'new'}, {'id': None}, {'size': 0}, {'name': None}, {'name': 'demo.zip'},
                        {'digest': 'invalid'},
                        {'browser_download_url': 'https://example.org/Demo.AppImage'}):
            with self.subTest(invalid=invalid):
                item = github_release('v2', 2)
                item['assets'][0].update(invalid)
                mock = self.setup_responses(response(data=self.identity),
                                            response(data=[item], headers={'Link': 'rel="next"'}))
                result = self.resolver.releases(self.source, online=True, force=True, for_update=True)
                self.assertEqual(2, mock.call_count)
                self.assertFalse(result.fresh)
                self.assertEqual('source_invalid_response', result.problem)
                self.assertFalse(result.releases)

    def test_partial_upload_does_not_replace_snapshot_or_allow_another_build(self):
        complete = github_release('v1')
        partial = github_release('v2', 2, names=['Demo-v2.AppImage', 'Demo-GTK-v2.AppImage'])
        partial['assets'][1]['state'] = 'new'
        self.setup_responses(response(data=self.identity), response(data=[complete]),
                             response(data=self.identity), response(data=[partial, complete]))
        initial = self.resolver.releases(self.source, online=True, for_update=True)
        result = self.resolver.releases(self.source, online=True, for_update=True, force=True)
        self.assertEqual('source_invalid_response', result.problem)
        self.assertFalse(result.fresh)
        self.assertEqual(initial.releases, result.releases)
        self.assertEqual(initial.releases, self.resolver.releases(self.source, online=False).releases)

    def test_rate_limit_keeps_old_releases_and_suppresses_further_requests(self):
        mock = self.setup_responses(response(data=self.identity), response(data=[github_release('v1')]),
                                    response(403, headers={'X-RateLimit-Remaining': '0', 'Retry-After': '120'}))
        self.assertTrue(self.resolver.releases(self.source, online=True).fresh)
        result = self.resolver.releases(self.source, online=True, force=True)
        self.assertFalse(result.fresh)
        self.assertEqual('source_rate_limited', result.problem)
        self.assertEqual('v1', result.releases[0].tag)
        self.assertFalse(self.resolver.releases(self.source, online=True, force=True).fresh)
        self.assertEqual(3, mock.call_count)

    def test_rejects_recreated_repository_and_preserves_pinned_publisher(self):
        mock = self.setup_responses(response(data=self.identity), response(data=[github_release('v1')]),
                                    response(data={'id': 8, 'full_name': 'Owner/Demo'}))
        self.resolver.releases(self.source, online=True)
        result = self.resolver.releases(self.source, online=True, force=True)
        self.assertFalse(result.fresh)
        self.assertEqual('source_identity_changed', result.problem)
        self.assertEqual(7, result.repository_id)
        self.assertEqual(3, mock.call_count)

    def test_verified_transfer_uses_canonical_repository_and_its_assets(self):
        redirect = {'Location': 'https://api.github.com/repositories/7'}
        moved = github_release('v1', repository='new-owner/demo')
        moved['assets'] += github_release('v1', names=['Foreign-v1-x86_64.AppImage'])['assets']
        mock = self.setup_responses(response(301, headers=redirect),
                                    response(data={'id': 7, 'full_name': 'New-Owner/Demo'}, headers={'ETag': '"repo"'}),
                                    response(data=[moved], headers={'ETag': '"releases"'}),
                                    response(301, headers=redirect), response(304), response(304))
        source = UpdateSource('github_releases', 'owner/demo')
        result = self.resolver.releases(source, online=True)
        self.assertTrue(result.fresh)
        self.assertEqual((7, 'new-owner/demo'), (result.repository_id, result.canonical_repository))
        self.assertEqual(['Demo-v1-x86_64.AppImage'], [a.name for a in result.releases[0].artifacts])
        self.assertEqual(['https://api.github.com/repos/owner/demo', 'https://api.github.com/repositories/7',
                          'https://api.github.com/repositories/7/releases?per_page=30&page=1'],
                         [call.args[0] for call in mock.call_args_list])
        self.assertFalse(any(call.kwargs['follow_redirects'] for call in mock.call_args_list))

        self.assertTrue(self.resolver.releases(source, online=True, force=True).fresh)
        self.assertEqual([None, '"repo"', '"releases"'],
                         [call.kwargs['headers'].get('If-None-Match') for call in mock.call_args_list[3:]])
        self.assertEqual(result.releases, self.resolver.releases(source, online=False).releases)
        pinned = self.resolver.releases(self.source, online=True)
        self.assertEqual('source_publisher_changed', pinned.problem)
        self.assertFalse(pinned.releases)

    def test_pinned_same_owner_rename_requires_matching_numeric_id(self):
        redirect = {'Location': 'https://api.github.com/repositories/7'}
        mock = self.setup_responses(response(301, headers=redirect),
                                    response(data={'id': 7, 'full_name': 'Owner/Renamed'}),
                                    response(data=[github_release('v1', repository='owner/renamed')]),
                                    response(301, headers=redirect),
                                    response(data={'id': 8, 'full_name': 'Owner/Renamed'}))
        result = self.resolver.releases(self.source, online=True)
        self.assertTrue(result.fresh)
        self.assertEqual('owner/renamed', result.canonical_repository)
        result = self.resolver.releases(self.source, online=True, force=True)
        self.assertFalse(result.fresh)
        self.assertEqual('source_identity_changed', result.problem)
        self.assertEqual(7, result.repository_id)
        self.assertEqual(5, mock.call_count)

    def test_rejects_unexpected_redirects_without_sending_next_request(self):
        for status, location in ((301, 'https://elsewhere.test/repositories/7'),
                                 (301, 'https://api.github.com/repos/other/demo'),
                                 (301, 'https://api.github.com/repositories/7?other=1'),
                                 (302, 'https://api.github.com/repositories/7')):
            with self.subTest(status=status, location=location):
                with patch('dylathleen.gems.appimage.sources.request',
                           return_value=self.context_for(response(status, headers={'Location': location}))) as mock:
                    result = self.resolver.releases(self.source, online=True)
                self.assertEqual('source_redirect_invalid', result.problem)
                self.assertFalse(result.releases)
                mock.assert_called_once()

    def test_unproven_name_change_and_release_redirect_are_rejected(self):
        mock = self.setup_responses(response(data={'id': 7, 'full_name': 'Other/Demo'}),
                                    response(data=self.identity),
                                    response(301, headers={'Location': 'https://api.github.com/repositories/7'}))
        self.assertEqual('source_identity_changed', self.resolver.releases(self.source, online=True).problem)
        self.assertEqual('source_redirect_invalid', self.resolver.releases(self.source, online=True).problem)
        self.assertEqual(3, mock.call_count)

    def test_distinguishes_missing_repository_from_denied_access(self):
        self.setup_responses(response(404), response(403))
        self.assertEqual('source_not_found', self.resolver.releases(self.source, online=True).problem)
        self.assertEqual('source_access_denied', self.resolver.releases(self.source, online=True).problem)

    def test_selects_only_one_variant_for_the_saved_mask(self):
        res = github_release('v2', 2, names=['Demo-2-x86_64.AppImage', 'Demo-2-GTK-x86_64.AppImage',
                                            'Demo-2-arm64.AppImage'])
        release = self.resolver._release('owner/demo', res)
        self.assertEqual(2, len(matching_assets(release, self.source)))
        mask = asset_mask('Demo-1-x86_64.AppImage', 'v1')
        assets = matching_assets(release, UpdateSource('github_releases', 'owner/demo', asset_glob=mask))
        self.assertEqual(['Demo-2-x86_64.AppImage'], [a.name for a in assets])
        res['assets'][0]['browser_download_url'] = 'https://github.com/another/demo/releases/download/v2/Demo-2-x86_64.AppImage'
        self.assertEqual(1, len(matching_assets(self.resolver._release('owner/demo', res), self.source)))

    def test_https_probe_requires_real_elf_header_and_keeps_validator(self):
        payload = image_bytes()
        res = response(206, headers={'Content-Range': f'bytes 0-63/{len(payload)}', 'ETag': '"one"'})
        res.iter_content.return_value = iter([payload[:64]])
        mock = self.setup_responses(res)
        source = UpdateSource('https', 'https://example.org/demo')
        result = HttpsSource().releases(source, online=True)
        self.assertTrue(result.fresh)
        self.assertEqual(len(payload), result.releases[0].artifacts[0].size)
        self.assertEqual('"one"', result.releases[0].artifacts[0].etag)
        self.assertEqual('bytes=0-63', mock.call_args.kwargs['headers']['Range'])
        self.assertFalse(HttpsSource().releases(source, online=False).fresh)

    def test_header_size_digest_and_signature_policy(self):
        path = self.root / 'Demo.AppImage'
        data = image_bytes()
        path.write_bytes(data)
        expected = Artifact('1', path.name, 'https://example.org/demo', len(data), sha256(data).hexdigest())
        self.assertEqual(expected.sha256, artifact.verify(path, expected))
        with self.assertRaisesRegex(SourceError, 'signature'):
            artifact.verify(path, expected, '/example/trusted.gpg')
        path.write_bytes(image_bytes(183))
        with self.assertRaisesRegex(SourceError, 'x86-64'):
            artifact.verify(path, expected)
        path.write_bytes(data[:-1] + b'x')
        with self.assertRaisesRegex(SourceError, 'SHA-256'):
            artifact.verify(path, expected)
        path.write_bytes(data[:-1])
        with self.assertRaisesRegex(SourceError, 'size'):
            artifact.verify(path, expected)

    def test_download_progress_reports_start_intermediate_and_end(self):
        res = response()
        res.iter_content.return_value = iter([b'abc', b'd', b'ef'])
        item = Artifact('1', 'Demo.AppImage', 'https://example.org/demo', 6)
        watcher = Mock(should_stop=Mock(return_value=False))
        path = self.root / 'image'
        with patch.object(artifact, 'request', return_value=self.context_for(res)), \
                patch.object(artifact, 'monotonic', side_effect=[0, 2, 2.1, 2.2]):
            artifact.download(path, item, watcher, 'Downloading Demo.AppImage')
        self.assertEqual(b'abcdef', path.read_bytes())
        reports = [call.args[0] for call in watcher.report_progress.call_args_list]
        self.assertEqual([None, 0, 3, 6], [report.bytes_done for report in reports])
        self.assertEqual([None, 0, .5, 1], [report.fraction for report in reports])
        self.assertEqual(1.5, reports[2].bytes_per_second)
        watcher.print.assert_not_called()

    def test_download_progress_without_size_and_interrupted(self):
        def interrupted():
            yield b'abc'
            raise SourceError('ConnectionError')

        res = response()
        res.iter_content.return_value = interrupted()
        item = Artifact('1', 'Demo.AppImage', 'https://example.org/demo')
        watcher = Mock(should_stop=Mock(return_value=False))
        path = self.root / 'image'
        with patch.object(artifact, 'request', return_value=self.context_for(res)), \
                patch.object(artifact, 'monotonic', side_effect=[0, 2]):
            with self.assertRaisesRegex(SourceError, 'ConnectionError'):
                artifact.download(path, item, watcher, 'Downloading Demo.AppImage')
        reports = [call.args[0] for call in watcher.report_progress.call_args_list]
        self.assertEqual([None, 0, 3], [report.bytes_done for report in reports])
        self.assertTrue(all(report.fraction is None for report in reports))
        watcher.print.assert_not_called()

    def test_identity_content_length_drives_progress_but_conflict_is_an_error(self):
        item = Artifact('1', 'Demo.AppImage', 'https://example.org/demo')
        path = self.root / 'image'
        for headers, expected in (({'Content-Length': '3'}, 1),
                                  ({'Content-Length': '10', 'Content-Encoding': 'gzip'}, None)):
            res = response(headers=headers)
            res.iter_content.return_value = iter([b'abc'])
            watcher = Mock(should_stop=lambda: False)
            with patch.object(artifact, 'request', return_value=self.context_for(res)):
                artifact.download(path, item, watcher, 'Demo')
            self.assertEqual(expected, watcher.report_progress.call_args.args[0].fraction)
        res = response(headers={'Content-Length': '2'})
        with patch.object(artifact, 'request', return_value=self.context_for(res)), \
                self.assertRaisesRegex(SourceError, 'does not match'):
            artifact.download(path, Artifact('1', item.name, item.url, 3), watcher, 'Demo')

    def test_authorization_is_stripped_from_other_https_hosts(self):
        session = Mock()
        session.get.side_effect = [
            self.context_for(response(302, headers={'Location': 'https://downloads.example/file'})),
            self.context_for(response(200)),
        ]
        with request('https://api.github.com/example', session=session,
                     headers={'Authorization': 'Bearer secret'}) as res:
            self.assertEqual(200, res.status_code)
        self.assertEqual({'Authorization': 'Bearer secret'}, session.get.call_args_list[0].kwargs['headers'])
        self.assertEqual({}, session.get.call_args_list[1].kwargs['headers'])
        with self.assertRaises(SourceError):
            with request('http://example.org/file', session=session):
                self.fail('HTTP request was accepted')
