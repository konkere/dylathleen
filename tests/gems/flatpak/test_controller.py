from collections import defaultdict
from unittest import TestCase
from unittest.mock import Mock, patch

from dylathleen.gems.flatpak.controller import FlatpakManager
from dylathleen.gems.flatpak.model import FlatpakApplication


class FlatpakManagerStateTest(TestCase):
    def setUp(self):
        context = Mock()
        context.i18n = defaultdict(str)
        context.cache_factory.new.return_value.get.return_value = None
        self.manager = FlatpakManager(context)
        self.manager._read_ignored_updates = Mock(return_value=set())

    @patch('dylathleen.gems.flatpak.controller.deployments')
    def test_update_list_respects_same_ignored_scopes_as_installed_table(self, deployments):
        row = dict(id='org.example.App', name='Example', origin='fixture', ref='app/org.example.App/x86_64/stable',
                   branch='stable', arch='x86_64', version='1', latest_version='1', update=True,
                   commit='a' * 12, target_commit='b' * 12)
        deployments.return_value = [dict(row, installation=scope) for scope in ('system', 'user')], True, True
        self.manager._read_ignored_updates.return_value = {'system:org.example.App:stable'}
        installed = self.manager.read_installed(None, internet_available=True).installed
        self.assertTrue(installed[0].is_update_ignored())
        self.assertFalse(installed[1].is_update_ignored())
        pending, = self.manager.list_updates_from_snapshot(True, {'updates': {}})
        self.assertEqual((pending.id, pending.version), ('org.example.App:stable:user', '1'))
        self.manager._read_ignored_updates.return_value.add('user:org.example.App:stable')
        self.assertEqual(self.manager.list_updates(True), [])

    @patch('dylathleen.gems.flatpak.controller.flatpak.search')
    @patch('dylathleen.gems.flatpak.controller.deployments')
    def test_search_distinguishes_branch_scope_architecture_and_origin(self, deployments, search):
        base = dict(id='org.example.App', name='Example', description='', branch='stable', origin='catalogue',
                    arch='x86_64', installation='user')
        search.return_value = [base, {**base, 'origin': 'alternate'}]
        installed = dict(base, runtime=False)
        scopes = ({'branch': 'beta'}, {'arch': 'i386'}, {'installation': 'system'})
        deployments.return_value = [dict(installed, **changes) for changes in scopes]
        with patch.object(self.manager, '_get_search_remote', return_value='user'):
            result = self.manager.search('Example', None)
            self.assertEqual(len(result.installed), 3)
            self.assertEqual([app.origin for app in result.new], ['catalogue', 'alternate'])
            deployments.return_value.append(installed)
            result = self.manager.search('Example', None)
            self.assertEqual([app.origin for app in result.new], ['alternate'])
        self.assertTrue(all(call.args == (False,) for call in deployments.call_args_list))

    @patch('dylathleen.gems.flatpak.controller.flatpak.downgrade')
    @patch('dylathleen.gems.flatpak.controller.flatpak.get_app_commits_data')
    @patch('dylathleen.gems.flatpak.controller.flatpak.get_commit', return_value='a' * 64)
    def test_downgrade_requires_the_installed_commit_in_history(self, get_commit, history, downgrade):
        self.manager._make_exports_dir = Mock(return_value=True)
        pkg = FlatpakApplication(id='org.example.App', name='Example', origin='fixture',
                                 ref='app/org.example.App/x86_64/stable', installation='user', installed=True)
        for entries in ([], [{'commit': 'b' * 64}, {'commit': 'c' * 64}]):
            history.return_value = entries
            self.assertFalse(self.manager.downgrade(pkg, None, Mock()))
        downgrade.assert_not_called()
        get_commit.assert_called_with(pkg.ref, 'user')


class FlatpakManagerSortUpdateOrderTest(TestCase):

    def setUp(self):
        self.manager = FlatpakManager(Mock())

    def test__sort_deps__only_apps(self):
        pkgs = [
            FlatpakApplication(id="org.gnome.gedit", name='Gedit', runtime=False),
            FlatpakApplication(id="com.spotify.Client", name='com.spotify.Client', runtime=False),
        ]

        sorted_list = self.manager.sort_update_order(pkgs)
        self.assertIsInstance(sorted_list, list)
        self.assertEqual(len(pkgs), len(sorted_list))

        for pkg in sorted_list:
            self.assertIn(pkg, pkgs)

    def test__sort_deps__one_app_one_runtime(self):
        pkgs = [
            FlatpakApplication(id="org.gnome.gedit", name='Gedit', runtime=False),
            FlatpakApplication(id="org.gnome.Platform", name='org.gnome.Platform', runtime=True),
        ]

        sorted_list = self.manager.sort_update_order(pkgs)
        self.assertIsInstance(sorted_list, list)
        self.assertEqual(len(pkgs), len(sorted_list))

        self.assertEqual(pkgs[1], sorted_list[0])
        self.assertEqual(pkgs[0], sorted_list[1])

    def test__sort_deps__two_apps_one_runtime(self):
        pkgs = [
            FlatpakApplication(id="org.gnome.gedit", name='Gedit', runtime=False),
            FlatpakApplication(id="org.gnome.Platform", name='org.gnome.Platform', runtime=True),
            FlatpakApplication(id="com.spotify.Client", name='com.spotify.Client', runtime=False)
        ]

        sorted_list = self.manager.sort_update_order(pkgs)
        self.assertIsInstance(sorted_list, list)
        self.assertEqual(len(pkgs), len(sorted_list))

        self.assertEqual(pkgs[1], sorted_list[0])
        self.assertEqual(pkgs[0], sorted_list[1])
        self.assertEqual(pkgs[2], sorted_list[2])

    def test_sort_deps_two_apps_two_runtimes(self):
        pkgs = [
            FlatpakApplication(id="org.gnome.gedit", name='Gedit', runtime=False),
            FlatpakApplication(id="org.gnome.Platform", name='Platform', runtime=True),
            FlatpakApplication(id="com.spotify.Client", name='Spotify', runtime=False),
            FlatpakApplication(id="org.freedesktop.Platform.GL.default", name='default', runtime=True)
        ]

        sorted_list = self.manager.sort_update_order(pkgs)
        self.assertIsInstance(sorted_list, list)
        self.assertEqual(len(pkgs), len(sorted_list))

        self.assertEqual(pkgs[1], sorted_list[0])
        self.assertEqual(pkgs[3], sorted_list[1])
        self.assertEqual(pkgs[0], sorted_list[2])
        self.assertEqual(pkgs[2], sorted_list[3])

    def test_sort_deps_two_apps_two_runtimes_one_partial(self):
        gnome_platform = FlatpakApplication(id="org.gnome.Platform", name='Platform', runtime=True)
        gnome_locale = FlatpakApplication(id="org.gnome.Platform.Locale", name="Locale", runtime=True, partial=True)
        gnome_locale.base_id = gnome_platform.id

        pkgs = [
            FlatpakApplication(id="org.gnome.gedit", name='Gedit', runtime=False),
            gnome_platform,
            FlatpakApplication(id="com.spotify.Client", name='Spotify', runtime=False),
            FlatpakApplication(id="org.freedesktop.Platform.GL.default", name='default', runtime=True),
            gnome_locale
        ]

        sorted_list = self.manager.sort_update_order(pkgs)
        self.assertIsInstance(sorted_list, list)
        self.assertEqual(len(pkgs), len(sorted_list))

        self.assertEqual(pkgs[4], sorted_list[0])
        self.assertEqual(pkgs[1], sorted_list[1])
        self.assertEqual(pkgs[3], sorted_list[2])
        self.assertEqual(pkgs[0], sorted_list[3])
        self.assertEqual(pkgs[2], sorted_list[4])

    def test_sort_deps_two_apps_two_runtimes_two_partials(self):
        gnome_platform = FlatpakApplication(id="org.gnome.Platform", name='Platform', runtime=True)
        gnome_locale = FlatpakApplication(id="org.gnome.Platform.Locale", name="Locale", runtime=True, partial=True)
        gnome_locale.base_id = gnome_platform.id

        platform_default = FlatpakApplication(id="org.freedesktop.Platform.GL.default", name='Default', runtime=True)
        platform_locale = FlatpakApplication(id="org.freedesktop.Platform.GL.Locale", name='Locale', runtime=True, partial=True)
        platform_locale.base_id = platform_default.id

        pkgs = [
            platform_locale,
            FlatpakApplication(id="org.gnome.gedit", name='Gedit', runtime=False),
            gnome_platform,
            FlatpakApplication(id="com.spotify.Client", name='Spotify', runtime=False),
            platform_default,
            gnome_locale
        ]

        sorted_list = self.manager.sort_update_order(pkgs)
        self.assertIsInstance(sorted_list, list)
        self.assertEqual(len(pkgs), len(sorted_list))

        self.assertEqual(platform_default.id, sorted_list[0].id)
        self.assertEqual(platform_locale.id, sorted_list[1].id)
        self.assertEqual(gnome_locale.id, sorted_list[2].id)
        self.assertEqual(gnome_platform.id, sorted_list[3].id)
        self.assertEqual('org.gnome.gedit', sorted_list[4].id)
        self.assertEqual('com.spotify.Client', sorted_list[5].id)
