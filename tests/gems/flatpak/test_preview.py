from unittest import TestCase
from unittest.mock import patch
import subprocess

from dylathleen.gems.flatpak.inventory import deployments, inventory
from dylathleen.gems.flatpak.model import FlatpakApplication


class PreviewTest(TestCase):
    local = 'org.example.App/x86_64/stable\tstore\taaaaaa\t3.2.4\tApp\tDescription\torg.example.Platform/x86_64/stable\tuser,current\n'
    ref = 'app/org.example.App/x86_64/stable'

    def preview(self, remote, refresh=''):
        with patch('dylathleen.gems.flatpak.inventory._read',
                   side_effect=[self.local, 'store\thttps://example.org\t', remote, refresh, remote]):
            return FlatpakApplication(**inventory('user', True)[0])

    def test_local_bundle_without_a_url_is_not_an_outage(self):
        from dylathleen.api.abstract.model import UpdateIssue
        with patch('dylathleen.gems.flatpak.inventory._read',
                   side_effect=[self.local, 'store\t\tdisabled,no-enumerate,no-gpg-verify']):
            rows = inventory('user', True)
        self.assertEqual(UpdateIssue.LOCAL_BUNDLE, rows[0]['update_issue'])

    def test_mixed_origins_are_checked_separately_for_each_scope(self):
        from dylathleen.api.abstract.model import UpdateIssue
        local = self.local + ''.join(self.local.replace('store', key) for key in ('disabled', 'missing', 'second'))
        remotes = 'store\thttps://example.org\t\ndisabled\tfile:///repo\tdisabled,no-gpg-verify\nsecond\tfile:///other\t'
        update = f'{self.ref}\tstore\tbbbbbb\t4'
        for scope in ('user', 'system'):
            for response in ('', OSError('offline')):
                errors = []
                with patch('dylathleen.gems.flatpak.inventory._read',
                           side_effect=[local, remotes, update, '', update, response]) as read:
                    rows = inventory(scope, True, errors)
                self.assertEqual(4, len(rows))
                self.assertTrue(rows[0]['update'])
                self.assertEqual(UpdateIssue.DISABLED, rows[1]['update_issue'])
                self.assertEqual(UpdateIssue.NO_SOURCE, rows[2]['update_issue'])
                self.assertEqual(UpdateIssue.ERROR if response else None, rows[3].get('update_issue'))
                self.assertEqual([scope] if response else [], errors)
                self.assertTrue(all('--' + scope in call.args for call in read.call_args_list))

    def test_remote_failure_preserves_local_inventory_without_confirming_versions(self):
        def read(command, *args):
            if command == 'list':
                return self.local if '--user' in args else ''
            raise OSError('offline')

        with patch('dylathleen.gems.flatpak.inventory._read', side_effect=read), patch('dylathleen.gems.flatpak.runtimes.annotate_runtimes'):
            rows, complete, checked = deployments(True, with_status=True)
        self.assertEqual([self.ref], [row['ref'] for row in rows])
        self.assertTrue(complete)
        self.assertFalse(checked)

    def test_unknown_version_survives_stale_cache(self):
        for version in ('', '3.0.6'):
            with self.subTest(version=version):
                app = self.preview(f'{self.ref}\tstore\tbbbbbb\t{version}\n')
                app.fill_cached_data({'version': '3.0.6', 'latest_version': '3.0.6'})
                self.assertTrue(app.update)
                self.assertEqual('3.2.4', app.version)
                self.assertIsNone(app.latest_version)
                self.assertIn('unknown', app.update_version_label({'flatpak.update.unknown': 'unknown'}))

    def test_scope_ref_and_origin(self):
        for ref, origin in [(self.ref, 'other'), (self.ref.replace('stable', 'beta'), 'store'),
                            (self.ref.replace('x86_64', 'aarch64'), 'store'),
                            (self.ref.replace('app/', 'runtime/'), 'store')]:
            self.assertFalse(self.preview(f'{ref}\t{origin}\tbbbbbb\t4').update)

    def test_catalogue_unavailable(self):
        app = self.preview(f'{self.ref}\tstore\tbbbbbb\t3.2.4', subprocess.TimeoutExpired('flatpak', 60))
        self.assertTrue(app.update)
        self.assertIsNone(app.latest_version)

    def test_same_commit(self):
        self.assertFalse(self.preview(f'{self.ref}\tstore\taaaaaa\t4').update)
