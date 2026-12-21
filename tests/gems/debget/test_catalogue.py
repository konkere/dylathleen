from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, mock

from dylathleen.gems.debget import catalogue, client, privileged as helper
from dylathleen.gems.debget.controller import DebGetManager

SOURCE = '''DEFVER=1
PRETTY_NAME="Example"
ARCHS_SUPPORTED="amd64 arm64"
CODENAMES_SUPPORTED="jammy noble"
WEBSITE="https://example.invalid"
SUMMARY="An example; no execution"
touch /untrusted/must-not-run
VERSION_PUBLISHED="$(unsafe-shell)"
get_github_releases "owner/project" latest
'''


class CatalogueTest(TestCase):
    def test_icon_identity_needs_one_installed_architecture(self):
        with mock.patch.object(catalogue.subprocess, 'run') as query:
            query.return_value.returncode = 0
            query.return_value.stdout = ('player\tamd64\tinstalled\nplayer\ti386\tinstalled\n'
                                         'tool\tamd64\tinstalled\ntool\ti386\tconfig-files\n')
            self.assertEqual({'tool': 'amd64'}, catalogue.installed_architectures(['tool', 'player']))

    def test_detect_reports_the_native_version_without_a_warning(self):
        manager = DebGetManager(SimpleNamespace(i18n={}, logger=mock.Mock()))
        for version in ('0.4.7', '0.4.8'):
            with self.subTest(version=version), mock.patch.object(client, 'native_version', return_value=version):
                manager.version_at = float('-inf')
                manager._detect()
                self.assertEqual(manager.version, version)
                self.assertIsNone(manager.warning)

    def test_installed_description_with_and_without_stale_data(self):
        manager = DebGetManager(SimpleNamespace(i18n={'debget.stale': 'Cached update',
                                                     'debget.update_unverified': 'Check failed'},
                                               logger=mock.Mock()))
        with TemporaryDirectory() as directory:
            recipes = catalogue.read_catalogue(Path(directory))
        summary = recipes['deb-get'][0].fields['SUMMARY']
        self.assertIn('direct downloads', summary)
        self.assertEqual(catalogue.fields(recipes['deb-get'][0].text)['SUMMARY'], summary)
        manager.system_snapshot = {'debget': {
            'deb-get': ('0.4.8', 'installed', 'github'), 'no-recipe': ('1.0', 'installed', 'direct')}}
        with (mock.patch.object(catalogue, 'read_catalogue', return_value=recipes),
              mock.patch.object(catalogue, 'machine', return_value=('amd64', 'jammy', 'ubuntu')),
              mock.patch.object(manager, '_config', return_value={'include_unsupported': False})):
            self.assertEqual([app.description for app in manager._apps(read_launch=False)], [summary, ''])
            manager.stale = {'debget:deb-get', 'debget:no-recipe'}
            manager.updates = {'deb-get': '0.5.0'}
            apps = manager._apps(read_launch=False)
            self.assertEqual([app.description for app in apps],
                             ['Cached update\n' + summary, 'Check failed'])
            self.assertEqual([app.update for app in apps], [True, False])

    def test_local_override_and_official_recipe_are_both_visible(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / '01-main.d').mkdir()
            (root / '99-local.d').mkdir()
            (root / '01-main.repo').write_text('https://example.invalid/repo\nexample\n#disabled\n')
            (root / '01-main.d/example').write_text(SOURCE)
            (root / '01-main.d/disabled').write_text(SOURCE)
            (root / '99-local.d/example').write_text(SOURCE.replace('Example', 'Local Example'))
            (root / '99-local.d/external').symlink_to(root / '01-main.d/example')
            with mock.patch('subprocess.run', side_effect=AssertionError('catalogue tried to run code')):
                recipes = catalogue.read_catalogue(root)
            local, official = recipes['example']
            self.assertEqual([local.repo, official.repo], ['99-local', '01-main'])
            self.assertEqual(local.fields['PRETTY_NAME'], 'Local Example')
            self.assertNotIn('VERSION_PUBLISHED', local.fields)
            self.assertTrue(recipes['disabled'][0].deprecated)
            self.assertNotIn('external', recipes)
            self.assertTrue(local.compatible('arm64', 'jammy', 'ubuntu'))
            self.assertFalse(local.compatible('arm64', 'bookworm', 'debian'))

    def test_registry_only_contains_valid_native_entries(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'installed').write_text('good 1 github\nbad 1 unsupported\n../evil 1 direct\n')
            self.assertEqual(helper.registered(root), {'good': 'github'})

    def test_save_backup_restore_and_delete_does_not_source_or_remove_package(self):
        with TemporaryDirectory() as directory:
            root = Path(directory) / 'deb-get'
            recipe = root / '99-local.d/example'
            sentinel = Path(directory) / 'executed'
            previous = f'DEFVER=1\ntouch "{sentinel}"\n'
            revised = 'DEFVER=2\n'
            with mock.patch.object(helper, 'ROOT', root), mock.patch.object(helper, 'secure', side_effect=lambda path,
                            **kwargs: path.exists()):
                helper.change_recipe({'operation': 'save', 'name': 'example', 'source': previous, 'expected': None})
                ledger = root / 'installed'
                ledger.write_text('example 1 direct\n')
                helper.change_recipe({'operation': 'save', 'name': 'example', 'source': revised,
                                      'expected': helper.hash_text(previous)})
                helper.change_recipe({'operation': 'restore', 'name': 'example', 'revision': helper.hash_text(previous),
                                      'expected': helper.hash_text(revised)})
                self.assertEqual(recipe.read_text(), previous)
                helper.change_recipe({'operation': 'delete', 'name': 'example', 'expected': helper.hash_text(previous)})
                self.assertFalse(recipe.exists())
                self.assertFalse(sentinel.exists())
                self.assertEqual(ledger.read_text(), 'example 1 direct\n')

    def test_shell_syntax_error_leaves_old_recipe_in_place(self):
        with TemporaryDirectory() as directory:
            root = Path(directory) / 'deb-get'
            recipe = root / '99-local.d/example'
            recipe.parent.mkdir(parents=True)
            recipe.write_text(SOURCE)
            with mock.patch.object(helper, 'ROOT', root), mock.patch.object(helper, 'secure', side_effect=lambda path,
                            **kwargs: path.exists()):
                with self.assertRaises(helper.DebGetError):
                    helper.change_recipe({'operation': 'save', 'name': 'example', 'source': 'if [ broken\n',
                                          'expected': helper.hash_text(SOURCE)})
            self.assertEqual(recipe.read_text(), SOURCE)

    def test_privileged_path_rejects_symlink(self):
        for name in ('../bad', '/etc/passwd', '-leading', 'with spaces'):
            with self.subTest(name=name), self.assertRaises(helper.DebGetError):
                helper.package(name)
        with TemporaryDirectory() as directory:
            link = Path(directory) / 'link'
            link.symlink_to('/etc/passwd')
            with self.assertRaises(helper.DebGetError):
                helper.recipe_text(link)
