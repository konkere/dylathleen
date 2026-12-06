import json
import os
import stat
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, mock

from dylathleen.gems.debget import client, privileged as helper


class NativePathTest(TestCase):
    def test_downloaded_recipe_group_write_is_limited_to_private_root_group(self):
        path = Path('/etc/deb-get/01-main.d/1password')
        directory = SimpleNamespace(st_mode=stat.S_IFDIR | 0o755, st_uid=0, st_gid=0)

        def verify(mode, gid=0, private=True, acl=False, downloaded=True):
            recipe = SimpleNamespace(st_mode=mode, st_uid=0, st_gid=gid)
            with (mock.patch.object(Path, 'lstat', autospec=True, side_effect=lambda part: recipe if part == path else directory),
                  mock.patch.object(helper, 'root_group_is_private', return_value=private),
                  mock.patch.object(os, 'listxattr', return_value=['system.posix_acl_access'] if acl else [])):
                return helper.secure(path, downloaded_recipe=downloaded)

        self.assertTrue(verify(stat.S_IFREG | 0o664))
        for mode, extras in (
                (stat.S_IFREG | 0o664, {'gid': 1000}),
                (stat.S_IFREG | 0o664, {'private': False}),
                (stat.S_IFREG | 0o664, {'acl': True}),
                (stat.S_IFREG | 0o664, {'downloaded': False}),
                (stat.S_IFREG | 0o666, {}),
                (stat.S_IFLNK | 0o777, {})):
            with self.subTest(mode=mode, **extras), self.assertRaises(helper.DebGetError):
                verify(mode, **extras)


class AptBoundaryTest(TestCase):
    def test_remove_and_purge_strip_autoremove(self):
        for verb in ('remove', 'purge'):
            with self.subTest(verb=verb):
                args = ['-q', '-y', '--autoremove', verb, 'fixture']
                self.assertEqual(helper.apt_plan(args, {'fixture'}, verb), ([verb, 'fixture'], {'fixture'}))

    def test_upgrade_with_empty_native_apt_registry_is_a_noop(self):
        self.assertEqual(helper.apt_plan(['-y', 'install', '--only-upgrade', ''], set(), 'upgrade'), ([], set()))

    def test_global_actions_and_unregistered_targets_fail_closed(self):
        for args in (['update'], ['-y', 'upgrade'], ['full-upgrade'], ['autoremove'],
                     ['remove', 'stray'], ['remove', 'fixture', 'stray'], ['-o', 'APT::Config=/tmp/other', 'remove', 'fixture']):
            with self.subTest(args=args):
                with self.assertRaises(helper.DebGetError):
                    helper.apt_plan(args, {'fixture'}, 'remove')
        with self.assertRaises(helper.DebGetError):
            helper.apt_plan(['install', 'fixture'], {'fixture'}, 'update')

    def test_simulation_blocks_removing_another_package(self):
        for verb, tag in (('remove', 'Remv'), ('purge', 'Purg')):
            with self.subTest(verb=verb), mock.patch.dict(os.environ, {
                'DG_ALLOWED': '["fixture"]', 'DG_ACTION': verb
            }), mock.patch.object(subprocess, 'run', return_value=SimpleNamespace(
                returncode=0, stdout=f'{tag} fixture [1]\nRemv stray [1]\n'
            )), mock.patch.object(subprocess, 'call') as commit:
                with self.assertRaisesRegex(helper.DebGetError, 'outside'):
                    helper.apt(['--autoremove', verb, 'fixture'])
                commit.assert_not_called()

    def test_missing_pre_dpkg_hook_stops_commit(self):
        with (mock.patch.dict(os.environ, {'DG_ALLOWED': '["fixture"]', 'DG_ACTION': 'remove',
                                          'DG_APT_HOOK': ''}), mock.patch.object(
                subprocess, 'run', return_value=SimpleNamespace(returncode=0, stdout='Remv fixture [1]')),
                mock.patch.object(subprocess, 'call') as commit):
            with self.assertRaisesRegex(helper.DebGetError, 'hook'):
                helper.apt(['remove', 'fixture'])
            commit.assert_not_called()

    def test_approved_removal_uses_exact_name(self):
        for verb in ('remove', 'purge'):
            with self.subTest(verb=verb), mock.patch.dict(os.environ, {
                'DG_ALLOWED': '["fixture"]', 'DG_ACTION': verb,
                'DG_APT_HOOK': '/usr/bin/true', 'DG_HELPER': str(helper.__file__)
            }), mock.patch.object(subprocess, 'run', return_value=SimpleNamespace(
                returncode=0, stdout='Remv fixture [1]\n'
            )), mock.patch.object(helper, 'secure'), mock.patch.object(helper, 'ask') as prompt, mock.patch.object(helper, 'emit'), \
                    mock.patch.object(subprocess, 'call', return_value=0) as commit:
                self.assertEqual(helper.apt(['--autoremove', verb, 'fixture']), 0)
                self.assertEqual(commit.call_args.args[0][-2:], [verb, 'fixture'])
                self.assertNotIn('--autoremove', commit.call_args.args[0])
                self.assertIn('APT::Get::AutomaticRemove=false', commit.call_args.args[0])
                prompt.assert_called_once()

    def test_native_commands_bypass_wrapper_and_keep_update_flags(self):
        for verb, expected in (('update', ['update']), ('upgrade', ['upgrade', '--dg-only'])):
            with (
                self.subTest(verb=verb),
                mock.patch.object(helper, 'secure'),
                mock.patch.object(helper, 'check_native_paths'),
                mock.patch.object(helper, 'install_guards'),
                mock.patch.object(helper, 'verify_native'),
                mock.patch.object(helper, 'registered', return_value={'fixture': 'apt'}),
                mock.patch.object(helper, 'has_recipe', return_value=False),
                mock.patch.object(helper, 'installed_versions', side_effect=[{'fixture': ('1', 'installed')},
                                                                            {'fixture': ('2', 'installed')}]),
                mock.patch.object(subprocess, 'check_output', side_effect=AssertionError('Unexpected version probe')),
                mock.patch.object(helper, 'TemporaryDirectory', return_value=TemporaryDirectory()),
            ):
                def invoke(args, env):
                    self.assertEqual(args, expected)
                    self.assertEqual(env['DISABLE_APT'], 'y')
                    if verb == 'update':
                        self.assertEqual(env['DEBGET_CACHE_RTN'], '0')
                    self.assertNotIn('fake_token', str(env))
                    config = Path(env['APT_CONFIG'])
                    blocker = str(Path(env['PATH']) / 'apt-block')
                    self.assertEqual(config.stat().st_mode & 0o777, 0o600)
                    self.assertIn(f'APT::Update::Pre-Invoke {{ "{blocker}"; }};', config.read_text())
                    self.assertIn(f'DPkg::Pre-Invoke {{ "{blocker}"; }};', config.read_text())
                    return 0

                with mock.patch.object(helper, 'run_native', side_effect=invoke) as native:
                    request = {'action': verb, 'token': 'fake_token', 'packages': []}
                    self.assertEqual(helper.native_request(request), 0)
                    native.assert_called_once()

    def test_missing_guard_never_invokes_debget(self):
        with (mock.patch.object(helper, 'GUARD', Path('/missing/dylathleen/guard')),
              mock.patch.object(helper, 'secure'), mock.patch.object(helper, 'check_native_paths'),
              mock.patch.object(helper, 'verify_native'), mock.patch.object(helper, 'registered', return_value={'fixture': 'apt'}),
              mock.patch.object(helper, 'installed_versions', return_value={'fixture': ('1', 'installed')}),
              mock.patch.object(helper, 'TemporaryDirectory', return_value=TemporaryDirectory()),
              mock.patch.object(helper, 'run_native') as native):
            with self.assertRaisesRegex(helper.DebGetError, 'cannot execute'):
                helper.native_request({'action': 'upgrade', 'packages': []})
            native.assert_not_called()

    def test_upgrade_requires_a_newer_installed_debian_version(self):
        before = {'fixture': '1:2.0'}
        for value in (('1:2.0', 'installed'), ('1:2.0~rc1', 'installed'), ('1:3.0', 'config-files'), None):
            with self.subTest(value=value), mock.patch.object(helper, 'installed_versions',
                                                               return_value={'fixture': value} if value else {}):
                with self.assertRaisesRegex(helper.DebGetError, 'fixture was not upgraded from version 1:2.0'):
                    helper.verify_upgrade(before, 'fixture')
        with mock.patch.object(helper, 'installed_versions', return_value={'fixture': ('1:2.0-1', 'installed')}):
            helper.verify_upgrade(before, 'fixture')

    def test_metadata_refresh_creates_the_cache_and_expires_only_selected_files(self):
        with TemporaryDirectory() as root:
            cache = Path(root) / 'cache'
            with (mock.patch.object(helper, 'CACHE', cache),
                  mock.patch.object(helper, 'secure', side_effect=lambda path, **_: path.exists())):
                helper.expire_metadata(['fixture'])
                for name in ('fixture.json_extract', 'fixture.html', 'fixture.deb', 'unrelated.html'):
                    (cache / name).touch()
                helper.expire_metadata(['fixture'])
                self.assertEqual({entry.name for entry in cache.iterdir()}, {'fixture.deb', 'unrelated.html'})

    def test_final_plan_cannot_remove_unrelated_package(self):
        lines = ['VERSION 2\n', 'name=value\n', '\n', 'fixture 1 > - **REMOVE**\n']
        helper.check_apt_hook(iter(lines), {'fixture'})
        with self.assertRaisesRegex(helper.DebGetError, 'outside'):
            helper.check_apt_hook(iter(lines + ['stray 1 > - **REMOVE**\n']), {'fixture'})
        with self.assertRaisesRegex(helper.DebGetError, 'protocol'):
            helper.check_apt_hook(iter(['VERSION 1\n']), {'fixture'})

    def test_selected_upgrade_validates_plan_without_an_extra_confirmation(self):
        plan = ('Inst fixture [1] (2 local [amd64])\nInst new-dep (3.4 local [all])\n'
                'Conf new-dep (3.4 local [all])\nConf fixture (2 local [amd64])')
        compare = subprocess.run
        with (mock.patch.dict(os.environ, {'DG_ALLOWED': '["fixture"]', 'DG_ACTION': helper.SELECTED_UPGRADE,
                                          'DG_APT_HOOK': '/usr/bin/true', 'DG_HELPER': str(helper.__file__)}),
              mock.patch.object(subprocess, 'run', side_effect=lambda command, *args, **kwargs: (
                  SimpleNamespace(returncode=0, stdout=plan) if command[0].endswith('apt-get')
                  else compare(command, *args, **kwargs))),
              mock.patch.object(helper, 'secure'), mock.patch.object(helper, 'ask') as prompt,
              mock.patch.object(helper, 'print', create=True), mock.patch.object(helper, 'emit'),
              mock.patch.object(subprocess, 'call', return_value=0) as commit):
            self.assertEqual(0, helper.apt(['install', 'fixture']))
            self.assertEqual(['install', '--only-upgrade', 'fixture'], commit.call_args.args[0][-3:])
            versions = json.loads(commit.call_args.kwargs['env']['DG_APPROVED_UPGRADE'])
            self.assertEqual({'fixture': ['1', '2'], 'new-dep': ['-', '3.4']}, versions)
            prompt.assert_not_called()
        header = ['VERSION 2\n', '\n']
        helper.check_apt_hook(iter(header + ['fixture 1 < 2 /path/fixture.deb\n',
                                             'fixture 1 < 2 **CONFIGURE**\n',
                                             'new-dep - < 3.4 /path/new-dep.deb\n']), set(), versions)
        for action in ('fixture 1 < 3 /path/fixture.deb\n', 'fixture 1 > - **REMOVE**\n',
                       'new-dep 3 < 3.4 /path/new-dep.deb\n', 'system-tool 1 < 2 /path/tool.deb\n'):
            with self.subTest(action=action), self.assertRaisesRegex(helper.DebGetError, 'changed'):
                helper.check_apt_hook(iter(header + [action]), set(), versions)

    def test_selected_upgrade_rejects_unrelated_installed_packages_and_unknown_plans(self):
        for change in ('Inst unrelated [1] (2 local [amd64])', 'Inst fixture [2] (1 local [amd64])',
                       'Conf unrelated (2 local [amd64])', 'Remv unrelated [1]', 'Inst malformed'):
            with self.subTest(change=change), self.assertRaises(helper.DebGetError):
                helper.selected_upgrade_plan([change], {'fixture'})

    def test_wget_uses_private_configuration_only_for_github_api(self):
        with (mock.patch.dict(os.environ, {'DG_WGET_CONFIG': '/run/private/wgetrc'}),
              mock.patch.object(subprocess, 'call', return_value=0) as command):
            helper.wget(['', '-q', 'https://api.github.com/repos/example/tool/releases'])
            self.assertIn('--config=/run/private/wgetrc', command.call_args.args[0])
            helper.wget(['-q', 'https://example.invalid/deb'])
            self.assertNotIn('--config=/run/private/wgetrc', command.call_args.args[0])

    def test_original_user_token_is_private_and_env_wins(self):
        with TemporaryDirectory() as directory, mock.patch.dict(os.environ, {'HOME': directory, 'DEBGET_TOKEN': ''}):
            path = Path(directory) / '.config/deb-get/github-token'
            path.parent.mkdir(parents=True)
            path.write_text('sample_token\n')
            path.chmod(0o600)
            self.assertEqual(client.user_token(), 'sample_token')
            path.chmod(0o644)
            with self.assertRaises(helper.DebGetError):
                client.user_token()
            with mock.patch.dict(os.environ, {'DEBGET_TOKEN': 'override'}):
                self.assertEqual(client.user_token(), 'override')

    def test_parsers_distinguish_updates_from_errors(self):
        self.assertEqual(client.pending_updates(['[+] foo (1) has an update pending. 2 is available.',
                                                '[*] WARNING! repo failed']), {'foo': '2'})
        self.assertEqual(client.pending_updates(['[!] ERROR! GitHub API rate limit exceeded']), {})
