import hashlib
import importlib.util
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from urllib.error import HTTPError
from unittest.mock import Mock, call, patch


SPEC = importlib.util.spec_from_file_location(
    'cloudsmith_release', Path(__file__).resolve().parents[1] / 'packaging/cloudsmith-release.py')
release = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(release)


class CloudsmithReleaseTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'dylathleen_1.0.0-1_all.deb'
        self.content = b'release package bytes'
        self.path.write_bytes(self.content)
        digest = hashlib.sha256(self.content).hexdigest()
        self.asset = {'name': self.path.name, 'state': 'uploaded', 'digest': f'sha256:{digest}'}
        self.github_release = {
            'tag_name': 'v1.0.0', 'draft': False, 'prerelease': False,
            'published_at': '2026-12-09', 'assets': [self.asset],
        }
        self.cloudsmith_package = {
            'slug_perm': 'TestPackage1', 'spdx_license': None,
            'name': 'dylathleen', 'format': 'deb', 'version': '1.0.0-1', 'filename': self.path.name,
            'checksum_sha256': digest, 'is_sync_failed': False, 'is_quarantined': False,
            'distro': {'slug': 'any-distro'}, 'distro_version': {'slug': 'any-version'},
            'architectures': [{'name': 'all'}], 'is_sync_completed': True, 'indexed': True,
            'is_downloadable': True, 'cdn_url': release.CLOUDSMITH_CDN + self.path.name,
        }

        self.detail = release.CLOUDSMITH_API + 'TestPackage1/'
        self.licensed = dict(self.cloudsmith_package, spdx_license='Zlib',
                             license_url='https://github.com/konkere/dylathleen/blob/main/LICENSE')
        opener = patch.object(release, 'urlopen')
        self.http = opener.start()
        self.addCleanup(opener.stop)

    def download(self, url, path):
        path.write_bytes(self.content)

    def test_release_must_be_stable_with_one_asset_and_a_digest(self):
        for fields, reason in (
                ({'draft': True}, 'published stable'),
                ({'prerelease': True}, 'published stable'),
                ({'published_at': None}, 'published stable'),
                ({'assets': [dict(self.asset, name='dylathleen_1.0.0-1+local1_all.deb')]}, 'exactly one'),
                ({'assets': [self.asset, self.asset]}, 'exactly one'),
                ({'assets': [dict(self.asset, digest=None)]}, 'SHA-256 digest')):
            with self.subTest(fields=fields), patch.object(
                    release, 'api_json', return_value={**self.github_release, **fields}):
                with patch.object(release, 'download') as download:
                    with self.assertRaisesRegex(ValueError, reason):
                        release.fetch_release('v1.0.0', self.path.parent)
                    download.assert_not_called()

    def test_candidate_tags_are_rejected_before_fetching_a_release(self):
        for tag in ('v0.7.5-rc.1', 'v0.7.5+local1', 'test-0.7.5'):
            with self.subTest(tag=tag), patch.object(release, 'api_json') as api_json:
                with self.assertRaisesRegex(ValueError, 'Specify a stable release tag'):
                    release.fetch_release(tag, self.path.parent)
                api_json.assert_not_called()

    def test_release_rejects_a_download_with_the_wrong_digest(self):
        self.asset['digest'] = 'sha256:' + '0' * 64
        with patch.object(release, 'api_json', return_value=self.github_release):
            with patch.object(release, 'download', self.download):
                with self.assertRaisesRegex(ValueError, 'SHA-256 mismatch'):
                    release.fetch_release('v1.0.0', self.path.parent)

    def publish(self, results, download=None):
        with patch.dict(os.environ, {'CLOUDSMITH_API_KEY': 'test-only'}):
            with patch.object(release, 'deb_field', return_value=self.cloudsmith_package['version']):
                with patch.object(release, 'api_json', side_effect=results) as api:
                    with patch.object(release, 'download', download or self.download):
                        with patch.object(release.time, 'sleep'):
                            release.publish(self.path, self.cloudsmith_package['checksum_sha256'])
        return api

    def test_changed_release_file_blocks_upload_before_cloudsmith_access(self):
        self.path.write_bytes(b'changed after release verification')
        with patch.object(release, 'api_json') as api_json:
            with self.assertRaisesRegex(ValueError, 'SHA-256 mismatch before publishing'):
                release.publish(self.path, self.cloudsmith_package['checksum_sha256'])
        api_json.assert_not_called()

    def test_new_package_disables_republishing(self):
        with patch.object(subprocess, 'run') as run:
            download = Mock(side_effect=self.download)
            api = self.publish([[], [self.cloudsmith_package], self.cloudsmith_package, self.licensed], download)
        self.assertEqual(download.call_count, 2)
        self.assertEqual(api.call_args_list[-2:], [call(self.detail, 'X-Api-Key', 'test-only')] * 2)
        self.http.assert_called_once()
        request, = self.http.call_args.args
        self.assertEqual(request.get_method(), 'PATCH')
        self.assertEqual(request.full_url, self.detail + 'update-license/')
        self.assertEqual(request.get_header('Content-type'), 'application/json')
        self.assertEqual(request.unredirected_hdrs['X-api-key'], 'test-only')
        self.assertEqual(json.loads(request.data), {
            'spdx_license': 'Zlib', 'license_url': 'https://github.com/konkere/dylathleen/blob/main/LICENSE'})
        self.assertEqual(self.path.read_bytes(), self.content)
        run.assert_called_once_with(
            ['cloudsmith', 'push', 'deb', '--no-republish', '--component', 'main',
             'konkere/dylathleen/any-distro/any-version', self.path], check=True)

    def test_retry_compares_the_public_download_without_uploading(self):
        with patch.object(subprocess, 'run') as run:
            self.publish([[self.cloudsmith_package], self.licensed])
        self.http.assert_not_called()
        run.assert_not_called()

    def test_cloudsmith_outage_fails_without_uploading(self):
        error = HTTPError(release.CLOUDSMITH_API, 503, 'Service Unavailable', None, None)
        with patch.object(subprocess, 'run') as run:
            with self.assertRaisesRegex(OSError, '503'):
                self.publish([error])
        run.assert_not_called()

    def test_retry_after_an_interrupted_upload_uses_the_package_that_arrived(self):
        error = subprocess.CalledProcessError(1, 'cloudsmith push')
        with patch.object(subprocess, 'run', side_effect=error) as run:
            with self.assertRaises(subprocess.CalledProcessError):
                self.publish([[]])
            self.publish([[self.cloudsmith_package], self.licensed])
        self.http.assert_not_called()
        run.assert_called_once()

    def test_conflict_blocks_upload(self):
        conflict = {**self.cloudsmith_package, 'checksum_sha256': 'other digest', 'filename': 'other.deb'}
        with patch.object(subprocess, 'run') as run:
            with self.assertRaisesRegex(ValueError, 'conflicting content'):
                self.publish([[conflict]])
        run.assert_not_called()

    def test_download_must_match_even_when_cloudsmith_reports_the_expected_digest(self):
        def altered_download(url, path):
            path.write_bytes(b'altered content')

        with self.assertRaisesRegex(ValueError, 'download differs'):
            self.publish([[self.cloudsmith_package]], altered_download)
        self.http.assert_not_called()

    def test_074_is_read_only_even_if_the_package_disappears(self):
        self.path = self.path.rename(self.path.with_name('dylathleen_0.7.4-1_all.deb'))
        self.cloudsmith_package.update(version='0.7.4-1', filename=self.path.name)
        with patch.object(subprocess, 'run') as run:
            self.publish([[self.cloudsmith_package]])
            with self.assertRaisesRegex(ValueError, 'read-only'):
                self.publish([[]])
        run.assert_not_called()
        self.http.assert_not_called()

    def test_ambiguous_or_unsafe_target_cannot_be_patched(self):
        package = self.cloudsmith_package
        for results in ([[package, package]], [[dict(package, slug_perm='../other')]],
                        [[package], dict(package, slug_perm='other')], [[package], dict(package, indexed=False)],
                        [[package], dict(package, version='0.7.4-1')], [[package], dict(package, is_quarantined=True)],
                        [[package], dict(package, checksum_sha256='different')]):
            with self.subTest(results=results), patch.object(subprocess, 'run') as run:
                with self.assertRaises(ValueError):
                    self.publish(results)
                run.assert_not_called()
                self.http.assert_not_called()

    def test_failed_patch_can_be_retried_without_uploading(self):
        package = self.cloudsmith_package
        self.http.side_effect = HTTPError(self.detail, 403, 'Forbidden', None, None)
        with patch.object(subprocess, 'run') as run:
            with self.assertRaisesRegex(ValueError, 'license update failed .*403'):
                self.publish([[package], package])
            self.http.side_effect = None
            self.publish([[package], package, self.licensed])
        run.assert_not_called()
        self.assertEqual(self.http.call_count, 2)

    def test_unreported_url_reapplies_the_same_fields_without_republishing(self):
        package = dict(self.cloudsmith_package, spdx_license='Zlib')
        with patch.object(subprocess, 'run') as run:
            for _ in range(2):
                self.publish([[package], package, package])
        run.assert_not_called()
        self.assertEqual(self.http.call_count, 2)
        first, second = self.http.call_args_list
        self.assertEqual(first.args[0].data, second.args[0].data)

    def test_patch_requires_independent_confirmation_of_license_and_identity(self):
        package = self.cloudsmith_package
        for changes in ({'spdx_license': None}, {'spdx_license': 'MIT'}, {'license_url': 'https://example.org/'},
                        {'license_url': None}, {'checksum_sha256': 'changed'}, {'slug_perm': 'other'},
                        {'is_downloadable': False}, {'architectures': [{'name': 'amd64'}]},
                        {'cdn_url': release.CLOUDSMITH_CDN + 'other.deb'}):
            with self.subTest(changes=changes):
                self.http.reset_mock()
                with self.assertRaises(ValueError):
                    self.publish([[package], package, dict(self.licensed, **changes)])
                self.http.assert_called_once()

    def test_changed_public_bytes_after_patch_fail_the_release(self):
        contents = iter([self.content, b'changed on CDN'])
        package = self.cloudsmith_package
        with self.assertRaisesRegex(ValueError, 'download differs'):
            self.publish([[package], package, self.licensed], lambda url, path: path.write_bytes(next(contents)))
        self.http.assert_called_once()

    def test_patch_timeout_after_server_commit_is_safe_to_retry(self):
        package = self.cloudsmith_package
        self.http.side_effect = TimeoutError
        with patch.object(subprocess, 'run') as run:
            with self.assertRaises(TimeoutError):
                self.publish([[package], package])
            self.publish([[package], self.licensed])
        run.assert_not_called()
        self.http.assert_called_once()
