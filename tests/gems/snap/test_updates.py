import io
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from dylathleen.cli.controller import CLIManager
from dylathleen.gems.snap import ROOT_DIR
from dylathleen.gems.snap.controller import SnapManager
from dylathleen.view.core.config import CoreConfigManager
from dylathleen.view.core.controller import GenericSoftwareManager
from dylathleen.view.qt.commons import new_pkgs_info, update_info
from dylathleen.view.qt.view_model import PackageView
from dylathleen.view.util.translation import I18n, get_locale_keys


class SnapUpdatesTest(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        locale = get_locale_keys('en')[1]
        locale.update(get_locale_keys('en', str(Path(ROOT_DIR) / 'resources/locale'))[1])
        self.i18n = I18n('en', locale, 'en', {})
        self.context = Mock(i18n=self.i18n, is_internet_available=lambda: True)
        self.config = CoreConfigManager().get_default_config()
        self.snapd = Mock()
        self.snapd.list_only_apps.return_value = []
        self.chromium = {'name': 'chromium', 'id': 'browser', 'version': '157.0.8103.38', 'revision': '3600',
                         'type': 'app', 'status': 'active', 'tracking-channel': 'latest/stable'}
        self.gnome = {'name': 'gnome-46-2404', 'id': 'runtime', 'version': '0+git.b31ceab-sdk0+git.ef6f7e9',
                      'revision': '180', 'type': 'app', 'status': 'active', 'tracking-channel': 'latest/beta'}
        self.snapd.list_all_snaps.return_value = [self.chromium, self.gnome]
        self.snapd.available_updates.return_value = [
            {**self.chromium, 'version': '158.0.8127.88', 'revision': '3610'},
            {**self.gnome, 'revision': 184, 'channel': 'latest/stable'},  # valid channel fallback from snapd
            {'id': 'runtime', 'name': 'gnome-46-2404_other', 'revision': '999'},
        ]
        for name, value in (('SnapdClient', Mock(return_value=self.snapd)),
                            ('snap.is_installed', Mock(return_value=True)),
                            ('snap.launch_choices', Mock(return_value=())),
                            ('snapd.is_running', Mock(return_value=True))):
            patcher = patch('dylathleen.gems.snap.controller.' + name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def manager(self):
        snap = SnapManager(self.context)
        snap.configman.file_path = str(self.root / 'snap.yml')
        snap.update_cache.path = self.root / 'snap-updates.json'
        return snap

    def test_tray_and_installed_view_share_version_and_revision_updates_with_both_settings(self):
        for select_channel in (False, True):
            with self.subTest(select_channel=select_channel):
                tray = self.manager()
                tray.configman.save_config({'install_channel': select_channel})
                with redirect_stdout(io.StringIO()) as output, patch('dylathleen.cli.controller.load', return_value={}):
                    CLIManager(GenericSoftwareManager([tray], self.context, self.config)).list_updates('json', True, True)
                updates = json.loads(output.getvalue())['updates']
                gui = self.manager()
                self.assertEqual(select_channel, gui.configman.get_config()['install_channel'])
                rows = GenericSoftwareManager([gui], self.context, self.config).read_installed().installed
                annotated = [(pkg.name, pkg.latest_version, pkg.target_revision) for pkg in rows if pkg.update]
                self.assertEqual([(row['name'], row['version'], row['revision']) for row in updates], annotated)
                chromium, gnome = rows
                self.assertEqual(chromium.latest_version, '158.0.8127.88')
                self.assertEqual(gnome.version, gnome.latest_version)
                self.assertIn('revision 180 → 184', gnome.update_version_label(self.i18n))
                self.assertEqual(gnome.tracking, 'latest/beta')
                self.assertEqual(gui.get_info(gnome)['target_revision'], '184')
                view = PackageView(gnome, self.i18n)
                self.assertFalse(view.update_checked)
                info = new_pkgs_info()
                update_info(view, info)
                self.assertEqual(info['napp_updates'], 1)
        self.snapd.available_updates.assert_called_once_with()
        self.snapd.find_by_name.assert_not_called()

    def test_switching_tracking_channel_invalidates_candidates_without_changing_revision(self):
        manager = self.manager()
        manager.list_updates(True)
        self.chromium['tracking-channel'] = 'latest/edge'
        self.snapd.available_updates.return_value = [dict(self.chromium, version='159.0', revision='3620')]
        browser, runtime = manager.read_installed(None, internet_available=True).installed
        self.assertEqual((browser.tracking, browser.rev, browser.target_revision), ('latest/edge', '3600', '3620'))
        self.assertFalse(runtime.update)
        self.assertEqual(self.manager().list_updates(True)[0].revision, '3620')
        self.assertEqual(self.snapd.available_updates.call_count, 2)

    def test_already_installed_target_and_other_instances_are_excluded(self):
        self.chromium['revision'] = '3610'
        self.gnome['revision'] = '184'
        self.assertEqual(self.manager().list_updates(True), [])
        self.snapd.available_updates.assert_called_once()

    def test_overlapping_readers_reuse_the_same_store_request(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(self.manager().list_updates, True) for _ in range(2)]
        self.assertEqual(jobs[0].result(), jobs[1].result())
        self.snapd.available_updates.assert_called_once_with()

    def test_change_channel_uses_tracking_even_when_installed_release_is_from_a_fallback(self):
        manager = self.manager()
        pkg = manager._map_to_app({**self.gnome, 'channel': 'latest/stable'}, installed=True)
        self.snapd.find_by_name.return_value = [{'name': pkg.name, 'channels': {'latest/stable': {}, 'latest/beta': {}}}]
        watcher = Mock()
        self.assertEqual(manager._request_channel_installation(pkg, None, self.snapd, watcher, exclude_current=True),
                         'latest/stable')
        select, = watcher.request_confirmation.call_args.kwargs['components']
        self.assertEqual([opt.value for opt in select.options], ['latest/stable'])
