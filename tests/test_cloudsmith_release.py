import hashlib
import importlib.util
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from urllib.error import HTTPError
from unittest.mock import patch


SPEC = importlib.util.spec_from_file_location(
    'cloudsmith_release', Path(__file__).resolve().parents[1] / 'packaging/cloudsmith-release.py')
release = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(release)


class CloudsmithReleaseTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'dylathleen_0.7.4-1_all.deb'
        self.content = b'release package bytes'
        self.path.write_bytes(self.content)
        digest = hashlib.sha256(self.content).hexdigest()
        self.asset = {'name': self.path.name, 'state': 'uploaded', 'digest': f'sha256:{digest}'}
        self.github_release = {
            'tag_name': 'v0.7.4', 'draft': False, 'prerelease': False,
            'published_at': '2026-12-09', 'assets': [self.asset],
        }
        self.cloudsmith_package = {
            'name': 'dylathleen', 'format': 'deb', 'version': '0.7.4-1', 'filename': self.path.name,
            'checksum_sha256': digest, 'is_sync_failed': False, 'is_quarantined': False,
            'distro': {'slug': 'any-distro'}, 'distro_version': {'slug': 'any-version'},
            'architectures': [{'name': 'all'}], 'is_sync_completed': True, 'indexed': True,
            'is_downloadable': True, 'cdn_url': release.CLOUDSMITH_CDN + self.path.name,
        }

    def download(self, url, path):
        path.write_bytes(self.content)

    def test_release_must_be_stable_with_one_asset_and_a_digest(self):
        for fields, reason in (
                ({'draft': True}, 'published stable'),
                ({'prerelease': True}, 'published stable'),
                ({'published_at': None}, 'published stable'),
                ({'assets': [dict(self.asset, name='dylathleen_0.7.4-1+local1_all.deb')]}, 'exactly one'),
                ({'assets': [self.asset, self.asset]}, 'exactly one'),
                ({'assets': [dict(self.asset, digest=None)]}, 'SHA-256 digest')):
            with self.subTest(fields=fields), patch.object(
                    release, 'api_json', return_value={**self.github_release, **fields}):
                with patch.object(release, 'download') as download:
                    with self.assertRaisesRegex(ValueError, reason):
                        release.fetch_release('v0.7.4', self.path.parent)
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
                    release.fetch_release('v0.7.4', self.path.parent)

    def publish(self, results, download=None):
        with patch.dict(os.environ, {'CLOUDSMITH_API_KEY': 'test-only'}):
            with patch.object(release, 'deb_field', return_value='0.7.4-1'):
                with patch.object(release, 'api_json', side_effect=results):
                    with patch.object(release, 'download', download or self.download):
                        with patch.object(release.time, 'sleep'):
                            release.publish(self.path, self.cloudsmith_package['checksum_sha256'])

    def test_changed_release_file_blocks_upload_before_cloudsmith_access(self):
        self.path.write_bytes(b'changed after release verification')
        with patch.object(release, 'api_json') as api_json:
            with self.assertRaisesRegex(ValueError, 'SHA-256 mismatch before publishing'):
                release.publish(self.path, self.cloudsmith_package['checksum_sha256'])
        api_json.assert_not_called()

    def test_new_package_disables_republishing(self):
        with patch.object(subprocess, 'run') as run:
            self.publish([[], [self.cloudsmith_package]])
        run.assert_called_once_with(
            ['cloudsmith', 'push', 'deb', '--no-republish', '--component', 'main',
             'konkere/dylathleen/any-distro/any-version', self.path], check=True)

    def test_retry_compares_the_public_download_without_uploading(self):
        with patch.object(subprocess, 'run') as run:
            self.publish([[self.cloudsmith_package]])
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
            self.publish([[self.cloudsmith_package]])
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
