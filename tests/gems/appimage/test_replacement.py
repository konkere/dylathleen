import json
import os
from collections import defaultdict
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import MagicMock, Mock, patch
from datetime import datetime, timezone

from dylathleen.api.abstract.controller import UpgradeRequirement, UpgradeRequirements
from dylathleen.commons.command_launcher import LauncherStore
from dylathleen.gems.appimage import controller, util
from dylathleen.gems.appimage import launchers
from dylathleen.gems.appimage.launchers import AppImageTarget
from dylathleen.gems.appimage.model import AppImage
from dylathleen.gems.appimage.catalogue import CatalogueEntry, CatalogueIndex, CatalogueSnapshot
from dylathleen.gems.appimage.sources import Artifact, Release, ReleaseResult, UpdateSource
from dylathleen.gems.appimage.tracking import select_current
from dylathleen.gems.appimage.transport import SourceError
from tests.gems.appimage.test_appdir import DESKTOP, PNG, SVG
from tests.gems.appimage.test_sources import image_bytes


class ReplacementTest(TestCase):
    def setUp(self):
        stack = self.stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(TemporaryDirectory()))
        self.live = root / 'installed' / 'demo-0'
        self.live.mkdir(parents=True)
        self.desktop = root / 'menu' / 'dylathleen_appimage_demo.desktop'
        self.desktop.parent.mkdir()
        self.desktop.write_text('original desktop')
        self.image = self.live / 'Demo-v1.AppImage'
        self.image.write_bytes(b'old image')
        self.image.chmod(0o755)
        self.link = root / 'bin' / 'demo'
        self.link.parent.mkdir()
        self.link.symlink_to(self.image)
        self.icon = self.live / 'logo.png'
        self.icon.write_bytes(b'original icon')
        self.ignored = root / 'updates_ignored.txt'
        self.ignored.write_text('Demo\nOther\n')
        self.source = root / 'Demo-v2.AppImage'
        self.source.write_bytes(b'incomplete download')
        self.update_source = UpdateSource('github_releases', 'example/demo', repository_id=8)
        self.old_asset = Artifact('10', 'Demo-1-x86_64.AppImage',
                                  'https://github.com/example/demo/releases/download/1/Demo-1-x86_64.AppImage')
        self.new_asset = Artifact('20', 'Demo-2-x86_64.AppImage',
                                  'https://github.com/example/demo/releases/download/2/Demo-2-x86_64.AppImage')
        self.older_asset = Artifact('05', 'Demo-0.9-x86_64.AppImage',
                                    'https://github.com/example/demo/releases/download/0.9/Demo-0.9-x86_64.AppImage')
        self.old_release = Release('1', '1', datetime(2026, 11, 20, tzinfo=timezone.utc), (self.old_asset,))
        self.new_release = Release('2', '2', datetime(2026, 11, 27, tzinfo=timezone.utc), (self.new_asset,))
        self.older_release = Release('0.9', '0.9', datetime(2026, 11, 11, tzinfo=timezone.utc), (self.older_asset,))
        self.pkg = AppImage(name='Demo', installed=True, install_dir=str(self.live), version='1',
                            symlink=str(self.link), icon_path=str(self.icon), updates_ignored=True,
                            url_download=self.old_asset.url, update_source=self.update_source,
                            current_release=select_current(self.update_source, self.old_release, self.old_asset))
        self.pkg.latest_version = '2'
        self.pkg.update = True
        self.pkg.update_candidate = self.update_source, self.new_release, self.new_asset
        self.metadata = self.live / 'data.json'
        self.metadata.write_text(json.dumps(self.pkg.get_data_to_cache()))
        self.original = {p: p.read_bytes() for p in (self.metadata, self.desktop, self.icon, self.image, self.ignored)}
        self.watcher = Mock()
        self.watcher.should_stop.return_value = False
        context = Mock()
        context.i18n = defaultdict(lambda: '{}')
        context.i18n['appimage.upgrade.failed'] = '{apps}'
        context.i18n['appimage.downgrade.versions'] = 'Installed: {current}. Target: {target}.'
        context.logger = Mock()
        context.is_internet_available.return_value = True
        self.manager = controller.AppImageManager(context)
        self.manager.configman.file_path = str(root / 'config' / 'appimage.yml')
        self.downloads = []

        def download(path, artefact, watcher, label):
            self.downloads.append(artefact.url)
            path.write_bytes(self.source.read_bytes())

        self.download = stack.enter_context(patch.object(controller.artifact, 'download', side_effect=download))
        self.manager.resolvers = Mock()
        self.manager.resolvers.releases.return_value = ReleaseResult(
            (self.new_release, self.old_release, self.older_release), True, 8)
        self.manager.catalogue = CatalogueIndex(root / 'catalogue.sqlite')
        for name, value in dict(INSTALLATION_DIR=self.live.parent, DESKTOP_ENTRIES_DIR=self.desktop.parent,
                                UPDATES_IGNORED_FILE=self.ignored, SYMLINKS_DIR=self.link.parent).items():
            stack.enter_context(patch.object(controller, name, str(value)))

    def upgrade(self):
        return self.manager.upgrade(UpgradeRequirements([], [], [UpgradeRequirement(self.pkg)], []), None, self.watcher)

    def assert_original(self):
        for p, content in self.original.items():
            self.assertTrue(p.exists(), str(p))
            self.assertEqual(content, p.read_bytes())
        self.assertEqual(str(self.image), os.readlink(self.link))
        self.assertEqual('1', self.pkg.version)
        self.assertEqual('1', self.manager.read_installed(None).installed[0].version)

    def _move_settings(self):
        self.target = self.live.parent.parent / 'Portable apps'
        self.desktop.write_text(f'[Desktop Entry]\nExec="{self.image}" %U\nIcon={self.icon}\n'
                                f'Path={self.live}\n[Desktop Action Open]\nExec="{self.image}" --open\n')
        view, = self.manager.get_settings()
        view.component.components[0].components[0].set_value(str(self.target))
        return view

    def test_duplicate_install_id_cannot_be_used_for_icon_even_in_a_limited_result(self):
        data = json.loads(self.metadata.read_text())
        data['install_id'] = 'same'
        self.metadata.write_text(json.dumps(data))
        other = self.live.parent / 'demo-1'
        other.mkdir()
        (other / 'data.json').write_bytes(self.metadata.read_bytes())
        app, = self.manager.read_installed(None, limit=1).installed
        self.assertIsNone(app.get_icon_identity())

    def test_missing_image_and_exec_errors_reach_the_caller(self):
        with patch.object(self.manager, '_launch_path', return_value=None):
            with self.assertRaises(FileNotFoundError):
                self.manager.launch(self.pkg)
        self.image.chmod(0o644)
        with self.assertRaises(PermissionError):
            self.manager.launch(self.pkg)

    def test_move_preserves_installation_identity_and_launch_integrations(self):
        view = self._move_settings()
        old, = self.manager.read_installed(None).installed
        self.manager.ignore_update(old)
        internal_link = self.live / 'current'
        internal_link.symlink_to(self.image)
        self.assertEqual((True, None), view.save(self.watcher))

        self.assertFalse(self.live.exists())
        self.assertTrue(self.ignored.read_text().startswith('Other\n'))
        new, = self.manager.read_installed(None).installed
        self.assertEqual(old.install_id, new.install_id)
        self.assertTrue(new.is_update_ignored())
        self.assertEqual(old.current_release, new.current_release)
        self.assertEqual(old.update_source, new.update_source)
        moved = self.target / self.live.name
        image = moved / self.image.name
        self.assertEqual(self.image.name, image.name)
        self.assertEqual(b'old image', image.read_bytes())
        self.assertEqual(0o755, image.stat().st_mode & 0o777)
        self.assertEqual(image, self.link.resolve(strict=True))
        self.assertEqual(image, (moved / 'current').resolve(strict=True))
        self.assertIn(f'Exec="{image}" %U', self.desktop.read_text())
        self.assertIn(f'Exec="{image}" --open', self.desktop.read_text())
        self.assertIn(f'Icon={moved / self.icon.name}', self.desktop.read_text())
        self.assertIn(f'Path={moved}', self.desktop.read_text())
        with patch.object(controller, 'start_application') as launch:
            self.manager.launch(old)
            launch.assert_called_once_with([str(image)])
        self.assertTrue(self.manager.uninstall(new, None, self.watcher).success)
        self.assertFalse(image.exists())
        self.assertFalse(self.desktop.exists())
        self.assertFalse(self.link.is_symlink())

    def test_unsafe_destination_permissions_are_reported_in_russian_without_chmod(self):
        from dylathleen.view.util.translation import get_locale_keys

        view = self._move_settings()
        locale_dir = str(Path(controller.get_icon_path()).parents[1] / 'locale')
        self.manager.i18n.update(get_locale_keys('ru', locale_dir)[1])
        self.target.mkdir()
        self.target.chmod(0o775)
        success, errors = view.save(self.watcher)
        self.assertFalse(success)
        self.assertIn('права 0775', errors[0])
        self.assertIn('группе или другим пользователям', errors[0])
        self.assertIn(str(self.target), errors[0])
        self.assertEqual(self.target.stat().st_mode & 0o777, 0o775)
        self.assertTrue(self.image.exists())
        self.assertEqual(self.image, self.link.resolve(strict=True))

    def test_move_with_conflict_or_failed_config_preserves_all_original_paths(self):
        view = self._move_settings()
        content = self.desktop.read_text()
        conflict = self.target / self.live.name
        conflict.mkdir(parents=True)
        self.target.chmod(0o755)
        sentinel = conflict / 'unrelated'
        sentinel.touch()
        ok, errors = view.save(self.watcher)
        self.assertFalse(ok)
        self.assertIn('already exists', errors[0])
        self.assertTrue(sentinel.exists())
        other_target = self.target.with_name('Other apps')
        view.component.components[0].components[0].set_value(str(other_target))
        with patch.object(self.manager.configman, 'save_config', side_effect=OSError('disk full')):
            ok, errors = view.save(self.watcher)
        self.assertFalse(ok)
        self.assertIn('disk full', errors[0])
        self.assertEqual(self.image, self.link.resolve(strict=True))
        self.assertEqual(content, self.desktop.read_text())
        self.assertEqual(self.live.parent, self.manager._root())
        self.assertEqual([], list(other_target.iterdir()))

    def test_short_launcher_follows_committed_move_and_only_owned_files_are_pruned(self):
        view = self._move_settings()
        old, = self.manager.read_installed(None).installed
        target = AppImageTarget(old.install_id, old.name)
        root = self.live.parent.parent
        user = LauncherStore(root / 'short-commands', os.geteuid(), root)
        system = LauncherStore(root / 'system-commands', os.geteuid(), root)
        self.stack.enter_context(patch.object(LauncherStore, 'user', return_value=user))
        self.stack.enter_context(patch.object(LauncherStore, 'system', return_value=system))
        script = target.script(True, os.geteuid())
        for name in ('demo-short', 'demo-modified'):
            user.save(name, target.key, os.geteuid(), True, script, protected=())
        owned = user.path / 'demo-short'
        edited = user.path / 'demo-modified'
        edited.write_text(script + '# user edit\n')
        foreign = user.path / 'foreign'
        foreign.write_text(script)
        previous_inode = owned.stat().st_ino
        self.assertEqual((True, None), view.save(self.watcher))
        new, = self.manager.read_installed(None).installed
        current = self.target / self.live.name / self.image.name
        self.assertEqual(new.install_id, target.install_id)
        self.assertEqual(target.executable(self.manager._root()), current)
        self.assertEqual(owned.stat().st_ino, previous_inode)
        self.assertEqual(owned.read_text(), script)
        self.assertEqual(edited.read_text(), script + '# user edit\n')

        caller = Mock(wraps=os, X_OK=os.X_OK, getuid=Mock(return_value=701), geteuid=Mock(return_value=701),
                      execv=Mock())
        with (patch.object(launchers, 'AppImageConfigManager', return_value=self.manager.configman),
              patch.object(launchers, 'INSTALLATION_DIR', self.live.parent),
              patch.object(launchers, 'DESKTOP_ENTRIES_DIR', self.desktop.parent),
              patch.object(launchers, 'os', caller)):
            launchers.run_appimage(701, target.install_id, ['--', 'two words'])
        caller.execv.assert_called_once_with(current, [str(current), '--', 'two words'])
        self.assertTrue(self.manager.uninstall(new, None, self.watcher).success)
        self.assertFalse(owned.exists())
        self.assertEqual(edited.read_text(), script + '# user edit\n')
        self.assertEqual(foreign.read_text(), script)
        with self.assertRaises(OSError):
            target.executable(self.manager._root())

    def test_short_launcher_keeps_previous_path_after_failed_move(self):
        view = self._move_settings()
        app, = self.manager.read_installed(None).installed
        target = AppImageTarget(app.install_id)
        with patch.object(self.manager.configman, 'save_config', side_effect=OSError('disk full')):
            self.assertFalse(view.save(self.watcher)[0])
        self.assertEqual(target.executable(self.manager._root()), self.image)
        self.assertEqual(self.image.read_bytes(), self.original[self.image])

    def test_short_launcher_resolves_updates_and_rollbacks_from_committed_image(self):
        installed, = self.manager.read_installed(None).installed
        target = AppImageTarget(installed.install_id)
        self.assertFalse(self.upgrade())
        self.assertEqual(target.executable(self.manager._root()).read_bytes(), self.original[self.image])
        self.prepare_candidate()
        self.assertTrue(self.upgrade())
        self.assert_updated('2')
        updated = target.executable(self.manager._root()).read_bytes()
        self.assertNotEqual(updated, self.original[self.image])
        self.assertTrue(self.downgrade())
        self.assert_updated('1')
        self.assertEqual(target.executable(self.manager._root()), self.image)

    def test_corrupt_upgrade_preserves_installation(self):
        self.assertFalse(self.upgrade())
        self.assert_original()

    def test_previous_data_keeps_menu_metadata_and_update_source(self):
        previous_data = json.loads(self.metadata.read_text())
        previous_data.update(categories=['Imported', 'Game', 'Emulator'],
                             source='github', repository='example/demo')
        self.metadata.write_text(json.dumps(previous_data))

        installed = self.manager.read_installed(None, internet_available=False).installed[0]

        self.assertTrue(installed.is_update_ignored())
        self.assertEqual(previous_data['url_download'], installed.url_download)
        self.assertEqual(previous_data['symlink'], installed.symlink)
        self.assertEqual('github', installed.source)
        self.assertEqual('example/demo', installed.repository)
        self.assertIn('Categories=Game;Emulator;\n', installed.to_desktop_entry())
        self.assertEqual(['Game', 'Emulator'], installed.get_data_to_cache()['categories'])
        self.assertNotIn('categories', self.manager.get_info(installed))
        self.assertEqual(previous_data, json.loads(self.metadata.read_text()))

    def test_missing_fields_are_independent_display_fallbacks(self):
        self.ignored.write_text('')
        self.manager.resolvers.releases.return_value = replace(
            self.manager.resolvers.releases.return_value, description='Project summary')
        for author in ('Publisher', '  ', None):
            for description in ('User summary', '  ', None):
                with self.subTest(author=author, description=description):
                    metadata = dict(self.pkg.get_data_to_cache(), author=author, description=description)
                    self.metadata.write_text(json.dumps(metadata))
                    app, = self.manager.read_installed(None, internet_available=True).installed
                    self.assertEqual((author or '').strip() or 'example', app.get_publisher())
                    self.assertEqual((description or '').strip() or 'Project summary', app.description)
                    self.assertFalse(app.is_trustable())
                    self.assertTrue(app.update)
                    self.assertIsNone(app.update_issue)
                    info = self.manager.get_info(app)
                    self.assertEqual(app.description, info['description'])
                    self.assertEqual(app.get_publisher(), info['author'])
                    self.assertNotEqual('Project summary', app.get_data_to_cache().get('description'))
                    self.assertNotEqual('example', app.get_data_to_cache().get('author'))
                    self.assertEqual(metadata, json.loads(self.metadata.read_text()))

    def test_installed_launcher_must_target_this_image_to_supply_a_localized_comment(self):
        from dylathleen.view.util.translation import I18n
        self.manager.i18n = I18n('ru', {}, 'en', {})
        self.manager.resolvers.cached_description.return_value = 'Project summary'
        for target, expected in ((self.image, 'Редактор'), (self.source, 'Project summary')):
            self.desktop.write_text(f'[Desktop Entry]\nType=Application\nName=Demo\nExec="{target}" %U\n'
                                    'Comment=Editor\nComment[ru]=Редактор\n')
            app, = self.manager.read_installed(None, internet_available=False).installed
            self.assertEqual(expected, app.description)
            self.assertNotIn('description', app.get_data_to_cache())
        self.manager.resolvers.releases.assert_not_called()

    def test_missing_or_changed_source_never_inherits_a_project_description_or_owner(self):
        self.manager.resolvers.cached_description.return_value = 'Project summary'
        app, = self.manager.read_installed(None).installed
        self.assertEqual('Project summary', app.description)
        app.repository = 'https://github.com/example/demo'
        app.update_source = UpdateSource('github_releases', 'second/demo', repository_id=9)
        self.assertEqual('second', app.get_publisher())
        self.assertFalse(app.description)
        for source in (None, UpdateSource('https', self.old_asset.url),
                       UpdateSource('github_releases', 'invalid'), UpdateSource('unknown', 'example/demo')):
            app.update_source = source
            self.assertFalse(app.description)
            self.assertFalse(app.get_publisher())

    def test_new_github_install_uses_display_metadata_without_writing_it_to_the_manifest(self):
        self.prepare_candidate()
        self.watcher.request_confirmation.return_value = True
        self.manager.resolvers.cached_description.return_value = 'Project summary'
        with patch.object(self.manager, '_source_form', return_value=(self.update_source, 'New')), \
                patch.object(controller.artifact, 'probe_x86_64'), \
                patch.object(controller.SymlinksVerifier, 'create_symlink'), \
                patch.object(self.manager, '_install', wraps=self.manager._install) as install:
            self.assertTrue(self.manager.install_source(None, self.watcher))
        app = install.call_args.args[0]
        self.assertEqual('Project summary', app.description)
        self.assertEqual('example', app.get_publisher())
        data = json.loads((Path(app.install_dir) / 'data.json').read_text())
        self.assertNotIn('author', data)
        self.assertNotIn('description', data)

    def test_ignored_installation_is_excluded_from_gui_and_tray_updates(self):
        pkg, = self.manager.read_installed(None, internet_available=True).installed
        self.assertTrue(pkg.is_update_ignored())
        self.assertEqual(self.manager.list_updates_from_snapshot(True, {'updates': {}}), [])
        self.manager.revert_ignored_update(pkg)
        current, = self.manager.read_installed(None, internet_available=True).installed
        pending, = self.manager.list_updates(True)
        self.assertTrue(current.update)
        self.assertEqual((pending.id, pending.version), (current.id, current.latest_version))

    def test_catalogue_search_reads_index_without_resolving_releases(self):
        adapter = Mock(id='appimagehub')
        icon = 'https://appimage.github.io/database/Other/icons/demo.png'
        screenshot = 'https://appimage.github.io/Other/screenshot.png'
        adapter.fetch.return_value = CatalogueSnapshot(
            (CatalogueEntry('test', 'Other', 'An editor', 'example/other', icon=icon, screenshot=screenshot),), 'test')
        self.manager.catalogue.refresh(adapter, 0)

        result = self.manager.search('editor', None)

        self.assertEqual(1, result.total)
        self.assertEqual('example/other', result.new[0].update_source.location)
        self.assertEqual(icon, result.new[0].icon_url)
        self.assertTrue(result.new[0].has_screenshots())
        self.assertEqual([screenshot], list(self.manager.get_screenshots(result.new[0])))
        self.assertIsNone(result.new[0].url_download)
        self.manager.resolvers.releases.assert_not_called()

    def test_catalogue_explains_page_only_and_missing_links_without_resolving_them(self):
        page = 'https://download.opensuse.org/repositories/example.AppImage.mirrorlist'
        adapter = Mock(id='appimagehub')
        adapter.fetch.return_value = CatalogueSnapshot((
            CatalogueEntry('page', 'Example OBS', '', page=page),
            CatalogueEntry('missing', 'Example no link', ''),
        ), 'test')
        self.manager.catalogue.refresh(adapter, 0)
        self.manager.i18n['appimage.source.catalogue_unsupported'] = 'Use a publisher address'
        self.manager.i18n['appimage.source.catalogue_no_link'] = 'The catalogue has no source link'

        packages = {pkg.name: pkg for pkg in self.manager.search('example', None).new}
        with_page, without_page = packages['Example OBS'], packages['Example no link']
        self.assertFalse(any(pkg.can_be_installed() for pkg in packages.values()))
        self.assertEqual('Use a publisher address', self.manager.get_info(with_page)['installation_status'])
        self.assertEqual(page, self.manager.get_info(with_page)['source_page'])
        self.assertEqual('The catalogue has no source link', self.manager.get_info(without_page)['installation_status'])
        self.manager.resolvers.releases.assert_not_called()

    def test_catalogue_install_confirms_canonical_publisher_and_keeps_catalogue_identity(self):
        adapter = Mock(id='appimagehub')
        adapter.fetch.return_value = CatalogueSnapshot((
            CatalogueEntry('moved', 'Moved', '', 'previous/demo'),
            CatalogueEntry('different', 'Moved', '', 'different/demo'),
        ), 'test')
        self.manager.catalogue.refresh(adapter, 0)
        self.manager.resolvers.releases.return_value = ReleaseResult((self.new_release,), True, 8,
                                                                      canonical_repository='example/demo')
        pkg = next(pkg for pkg in self.manager.search('Moved', None).new if pkg.catalogue_id == 'moved')
        self.prepare_candidate()
        with patch.object(controller.artifact, 'probe_x86_64'), \
                patch.object(controller.SymlinksVerifier, 'create_symlink'):
            self.watcher.request_confirmation.return_value = False
            self.assertFalse(self.manager.install(pkg, None, None, self.watcher).success)
            self.download.assert_not_called()
            self.assertEqual('previous/demo', pkg.update_source.location)
            self.assertIn('https://github.com/example/demo', self.watcher.request_confirmation.call_args.kwargs['body'])
            self.watcher.request_confirmation.return_value = True
            self.assertTrue(self.manager.install(pkg, None, None, self.watcher).success)

        result = self.manager.search('Moved', None)
        installed, = result.installed
        self.assertEqual('moved', installed.catalogue_id)
        self.assertEqual('example/demo', installed.update_source.location)
        self.assertEqual(8, installed.update_source.repository_id)
        self.assertEqual(['different'], [item.catalogue_id for item in result.new])

    def prepare_candidate(self, customize=None):
        self.source.write_bytes(image_bytes())

        def extract(cmd, cwd):
            root = Path(cwd) / 'squashfs-root'
            root.mkdir()
            (root / 'AppRun').touch(mode=0o755)
            entry = root / 'usr' / 'share' / 'applications' / 'demo.desktop'
            entry.parent.mkdir(parents=True)
            entry.write_text('[Desktop Entry]\nType=Application\nName=Demo\nExec=demo %f\nIcon=demo\nCategories=Game;\n')
            (root / 'demo.png').write_bytes(PNG)
            if customize:
                customize(root)
            return MagicMock()

        self.stack.enter_context(patch.object(controller, 'SimpleProcess', side_effect=extract))
        return self.stack.enter_context(patch.object(controller.ProcessHandler, 'handle_simple',
                                                    return_value=(True, '')))

    def downgrade(self):
        return self.manager.downgrade(self.pkg, None, self.watcher)

    def manual_update(self):
        def choose(components, **kwargs):
            chooser, version = components[0].components
            chooser.file_path = str(self.source)
            version.value = 'manual'
            return True

        self.watcher.request_confirmation.side_effect = choose
        self.pkg.imported = True
        return self.manager.update_file(self.pkg, None, self.watcher)

    def assert_updated(self, version):
        self.assertEqual(version, self.pkg.version)
        self.assertEqual(version, self.manager.read_installed(None).installed[0].version)
        self.assertEqual(self.source.read_bytes(), self.image.read_bytes())
        self.assertEqual(str(self.image), os.readlink(self.link))
        self.assertEqual(self.image.read_bytes(), self.link.read_bytes())
        self.assertTrue(os.access(self.image, os.X_OK))
        self.assertEqual(PNG, self.icon.read_bytes())
        self.assertIn(f'Exec="{self.image}" %f', self.desktop.read_text())
        self.assertIn(f'Icon={self.icon}', self.desktop.read_text())
        self.assertIn('Categories=Game;\n', self.desktop.read_text())
        self.assertEqual(self.original[self.ignored], self.ignored.read_bytes())
        self.assertFalse(list((self.live.parent / '.transactions').iterdir()))

    def link_menu(self):
        from dylathleen.commons.icon_choices import IconChoices, icon_key
        from tests.common.test_icon_choices import image

        home = self.live.parent.parent / 'profile'
        self.stack.enter_context(patch.dict(os.environ, HOME=str(home), XDG_DATA_HOME=str(home)))
        self.stack.enter_context(patch.object(controller, 'AppImageConfigManager', return_value=self.manager.configman))
        self.desktop = home / 'applications' / self.desktop.name
        self.desktop.parent.mkdir(parents=True)
        self.stack.enter_context(patch.object(controller, 'DESKTOP_ENTRIES_DIR', str(self.desktop.parent)))
        self.stock = (f'[Desktop Entry]\nType=Application\nName=Demo\nExec="{self.image}" %U\nIcon={self.icon}\n'
                      'Icon[ru]=localized\n[Desktop Action Help]\nName=Help\nExec=/bin/true\nIcon=action\n')
        self.desktop.write_text(self.stock)
        self.pkg, = self.manager.read_installed(None).installed
        self.pkg.update_candidate = self.update_source, self.new_release, self.new_asset
        self.store = IconChoices()
        self.key = icon_key(self.pkg)
        self.choice = self.store.save(self.key, image(), 'theme', 'player', menu=True, model=self.pkg)
        self.assertEqual(2, self.desktop.read_text().count(self.choice.filename))
        self.assertIn('Icon=action', self.desktop.read_text())

    def test_uninstall_with_missing_image_and_no_desktop(self):
        self.desktop.unlink()
        self.image.unlink()
        self.assertTrue(self.manager.uninstall(self.pkg, None, self.watcher).success)
        self.assertFalse(self.live.exists())

    def test_appimage_uninstall_rechecks_launcher_after_ownership_check(self):
        self.link_menu()
        linked = controller.menu.linked

        def edit(*args):
            binding = linked(*args)
            self.desktop.write_text('external change')
            return binding

        with patch.object(controller.menu, 'linked', side_effect=edit):
            self.assertFalse(self.manager.uninstall(self.pkg, None, self.watcher).success)
        self.assertTrue(self.live.is_dir())
        self.assertEqual('external change', self.desktop.read_text())

    def test_harbor_preserves_original_managed_launcher(self):
        from dylathleen.commons import harbor_move
        from dylathleen.view.core.config import CoreConfigManager
        self.link_menu()
        root = self.store.directory.parent
        target = root.parent / 'moved'
        with patch('dylathleen.view.core.config.FILE_PATH', str(root.parent / 'config.yml')):
            manager = CoreConfigManager()
            harbor_move.save(manager, manager.get_config(), root, str(target))
            self.assertIn(str(target / 'icons' / self.choice.filename), self.desktop.read_text())
            self.store.reset(self.key, model=self.pkg, expected=self.store.load(self.key)[0])
            self.assertEqual(self.stock, self.desktop.read_text())

    def test_menu_toggle_and_linked_uninstall(self):
        self.link_menu()
        personal = self.store.set_menu(self.key, menu=False, model=self.pkg, expected=self.choice)
        self.assertEqual(self.stock, self.desktop.read_text())
        self.store.set_menu(self.key, menu=True, model=self.pkg, expected=personal)
        self.assertTrue(self.manager.uninstall(self.pkg, None, self.watcher).success)
        self.assertFalse(self.desktop.exists())
        self.assertFalse(self.live.exists())

    def _remove_linked_appimage(self, enabled):
        from dylathleen.commons.icon_cleanup import plan

        self.link_menu()
        with patch.dict(os.environ, XDG_DATA_DIRS=str(self.live.parent / 'lower'),
                        XDG_CONFIG_HOME=str(self.live.parent / 'config')):
            cleanup = plan(self.pkg)
            cleanup.enabled = enabled
            self.assertTrue(self.manager.uninstall(self.pkg, None, self.watcher).success)
            self.assertFalse(self.desktop.exists() or self.live.exists())
            self.assertTrue(cleanup.apply())
            self.assertEqual(not enabled, (self.store.directory / self.choice.filename).exists())
            self.assertEqual(not enabled, bool(self.store.load(self.key)[0]))

    def test_appimage_launcher_removed_even_if_personal_icons_are_kept(self):
        self._remove_linked_appimage(False)

    def test_appimage_cleanup_does_not_require_the_removed_launcher(self):
        self._remove_linked_appimage(True)

    def test_menu_override_follows_replacement_and_move_then_restores_latest_stock(self):
        self.link_menu()
        self.prepare_candidate()
        self.assertTrue(self.upgrade())
        self.assertIn('Categories=Game;', self.desktop.read_text())
        self.assertIn(self.choice.filename, self.desktop.read_text())
        target = self.live.parent.parent / 'Portable apps'
        view, = self.manager.get_settings()
        view.component.components[0].components[0].set_value(str(target))
        with patch.object(self.manager.configman, 'save_config', side_effect=OSError):
            self.assertFalse(view.save(self.watcher)[0])
        self.assertIn(self.choice.filename, self.desktop.read_text())
        self.assertTrue(view.save(self.watcher)[0])
        app, = self.manager.read_installed(None).installed
        self.assertIn(self.choice.filename, self.desktop.read_text())
        self.store.reset(self.key, model=app, expected=self.choice)
        text = self.desktop.read_text()
        self.assertIn('Categories=Game;', text)
        self.assertIn(f'Icon={target / self.live.name / self.icon.name}', text)
        self.assertNotIn('localized', text)
        self.assertNotIn(self.choice.filename, text)
        self.desktop.write_text(text + '# owner edit\n')
        self.assertFalse(self.manager.uninstall(app, None, self.watcher).success)
        self.assertTrue(self.desktop.read_text().endswith('# owner edit\n'))
        self.assertTrue(Path(app.install_dir).exists())

    def test_menu_override_survives_aborted_replacement(self):
        self.link_menu()
        self.prepare_candidate()
        original = self.desktop.read_bytes()
        replace_file = os.replace

        def fail_commit(src, dst):
            if dst == self.image:
                raise OSError('injected failure')
            replace_file(src, dst)

        with patch.object(os, 'replace', side_effect=fail_commit):
            self.assertFalse(self.upgrade())
        self.assertEqual(original, self.desktop.read_bytes())
        self.store.reset(self.key, model=self.pkg, expected=self.choice)
        self.assertEqual(self.stock, self.desktop.read_text())

    def test_appimage_foreign_menu_edit_blocks_reset_upgrade_move_and_uninstall(self):
        self.link_menu()
        content = self.desktop.read_text() + '# edited\n'
        self.desktop.write_text(content)
        with self.assertRaises(ValueError):
            self.store.reset(self.key, model=self.pkg, expected=self.choice)
        self.prepare_candidate()
        self.assertFalse(self.upgrade())
        view, = self.manager.get_settings()
        view.component.components[0].components[0].set_value(str(self.live.parent.parent / 'other'))
        self.assertFalse(view.save(self.watcher)[0])
        self.assertFalse(self.manager.uninstall(self.pkg, None, self.watcher).success)
        self.assertEqual(content, self.desktop.read_text())
        self.assertEqual(b'old image', self.image.read_bytes())

    def test_upgrade(self):
        self.prepare_candidate()
        self.assertTrue(self.upgrade())
        self.assert_updated('2')

    def assert_icon(self, pkg, path, content):
        self.assertEqual(content, path.read_bytes())
        self.assertFalse(path.is_symlink())
        self.assertEqual(str(path), pkg.get_disk_icon_path())
        self.assertEqual(str(path), pkg.icon_url)
        self.assertEqual(str(path), json.loads(Path(pkg.get_disk_data_path()).read_text())['icon_path'])
        desktop = Path(self.manager._gen_desktop_entry_path(pkg)).read_text()
        self.assertIn(f'\nIcon={path}\n', desktop)

    @staticmethod
    def remove_launcher(root):
        (root / 'usr/share/applications/demo.desktop').unlink()

    def test_install_without_launcher_uses_direct_command_and_no_unrelated_icon(self):
        self.prepare_candidate(self.remove_launcher)
        pkg = AppImage(name='Без ярлыка', version='1', manual_update=True, local_file_path=str(self.source),
                       url_icon='https://appimage.github.io/database/demo.png')
        with patch.object(controller.SymlinksVerifier, 'create_symlink'):
            self.assertTrue(self.manager.install(pkg, None, None, self.watcher).success)
        self.watcher.request_confirmation.assert_not_called()
        image = Path(pkg.install_dir) / 'без-ярлыка.AppImage'
        desktop = Path(self.manager._gen_desktop_entry_path(pkg))
        self.assertIn(f'Name={pkg.name}\nExec={util.desktop_exec(image)}\n', desktop.read_text())
        self.assertNotIn('Icon=', desktop.read_text())
        self.assertIsNone(pkg.icon_url)
        self.assertNotIn('icon_path', json.loads(Path(pkg.get_disk_data_path()).read_text()))
        with patch.object(controller, 'start_application') as launch:
            self.manager.launch(pkg)
            launch.assert_called_once_with([str(image)])

    def test_broken_launcher_uses_diricon_and_ambiguous_downgrade_keeps_it(self):
        def broken(root):
            (root / 'demo.desktop').write_bytes(b'\xff')
            (root / '.DirIcon').write_bytes(SVG)

        def ambiguous(root):
            for name in ('helper', 'other'):
                (root / f'{name}.desktop').write_bytes(DESKTOP.replace(b'editor', name.encode()))
                (root / f'{name}.png').write_bytes(PNG)

        self.prepare_candidate(broken)
        self.assertTrue(self.upgrade())
        self.watcher.request_confirmation.assert_not_called()
        logo = self.live / 'logo.svg'
        direct = f'Name=Demo\nExec={util.desktop_exec(self.image)}\n'
        self.assertIn(direct, self.desktop.read_text())
        self.assert_icon(self.pkg, logo, SVG)
        self.prepare_candidate(ambiguous)
        self.assertTrue(self.downgrade())
        self.watcher.request_confirmation.assert_called_once()  # Standard version confirmation only.
        self.assertEqual('1', self.pkg.version)
        self.assertIn(direct, self.desktop.read_text())
        self.assert_icon(self.manager.read_installed(None).installed[0], logo, SVG)

    def test_update_drops_corrupt_previous_icon_when_no_new_icon_is_identifiable(self):
        self.prepare_candidate(self.remove_launcher)
        self.assertTrue(self.upgrade())
        self.assertIsNone(self.pkg.icon_path)
        self.assertIsNone(self.manager.read_installed(None).installed[0].icon_url)
        self.assertNotIn('icon_path', json.loads(self.metadata.read_text()))
        self.assertNotIn('Icon=', self.desktop.read_text())
        self.assertEqual(self.original[self.icon], self.icon.read_bytes())

    def test_generated_launcher_rolls_back_on_failed_publication(self):
        self.prepare_candidate(self.remove_launcher)
        published = []
        replace = os.replace

        def fail_commit(src, dst):
            if dst == self.image:
                published.append(self.desktop.read_text())
                raise OSError('injected commit failure')
            replace(src, dst)

        with patch.object(os, 'replace', side_effect=fail_commit):
            self.assertFalse(self.upgrade())
        self.assertEqual(1, len(published))
        self.assertIn(f'Exec={util.desktop_exec(self.image)}\n', published[0])
        self.assert_original()

    def test_missing_or_unsafe_apprun_still_aborts_before_publication(self):
        for target in (None, self.image, 'AppRun'):
            def unsafe(root):
                self.remove_launcher(root)
                run = root / 'AppRun'
                run.unlink()
                if target:
                    run.symlink_to(target)

            with self.subTest(target=target):
                self.prepare_candidate(unsafe)
                self.assertFalse(self.upgrade())
                self.assert_original()

    def test_upgrade_and_downgrade_follow_main_icon_and_keep_action_icons(self):
        def custom(root):
            (root / 'app.desktop').write_text('[Desktop Entry]\nType=Application\nName=Demo\nExec=demo %f\n'
                                              'Icon=primary\nIcon[ru]=localized\n'
                                              '[Desktop Action Help]\nIcon=demo\nExec=demo --help\n')
            (root / 'primary.svg').write_bytes(SVG)
            (root / '.DirIcon').symlink_to('demo.png')

        self.prepare_candidate(custom)
        self.assertTrue(self.upgrade())
        self.assert_icon(self.pkg, self.live / 'logo.svg', SVG)
        self.assertIn('Icon[ru]=localized\n', self.desktop.read_text())
        self.assertIn('[Desktop Action Help]\nIcon=demo\n', self.desktop.read_text())
        self.prepare_candidate()
        self.assertTrue(self.downgrade())
        self.assert_icon(self.pkg, self.icon, PNG)
        self.assert_icon(self.manager.read_installed(None).installed[0], self.icon, PNG)

    def test_move_then_upgrade_without_usable_icon_keeps_moved_logo(self):
        self.icon.write_bytes(PNG)
        view = self._move_settings()
        self.pkg, = self.manager.read_installed(None).installed
        self.pkg.update_candidate = self.update_source, self.new_release, self.new_asset
        self.assertEqual((True, None), view.save(self.watcher))
        moved = self.target / self.live.name / 'logo.png'
        self.assert_icon(self.manager.read_installed(None).installed[0], moved, PNG)
        self.prepare_candidate(lambda root: (root / 'demo.png').write_bytes(b'broken'))
        self.assertTrue(self.upgrade())
        self.assert_icon(self.pkg, moved, PNG)
        self.assert_icon(self.manager.read_installed(None).installed[0], moved, PNG)

    def test_failed_switch_to_diricon_restores_previous_logo_and_manifest(self):
        def custom(root):
            (root / 'demo.png').unlink()
            (root / '.DirIcon').write_bytes(SVG)

        self.prepare_candidate(custom)
        replace = os.replace
        published = []

        def fail_commit(src, dst):
            if dst == self.image:
                published.append((self.live / 'logo.svg').read_bytes())
                raise OSError('injected commit failure')
            replace(src, dst)

        with patch.object(os, 'replace', side_effect=fail_commit):
            self.assertFalse(self.upgrade())
        self.assertEqual([SVG], published)
        self.assertFalse((self.live / 'logo.svg').exists())
        self.assert_original()

    def test_downgrade_with_newer_release_available(self):
        self.prepare_candidate()
        self.assertTrue(self.downgrade())
        self.watcher.request_confirmation.assert_called_once()
        self.assertEqual('Installed: 1. Target: 0.9.', self.watcher.request_confirmation.call_args.kwargs['body'])
        self.assertEqual([self.older_asset.url], self.downloads)
        self.assert_updated('0.9')

    def test_downgrade_declined_before_download(self):
        self.watcher.request_confirmation.return_value = False
        self.assertFalse(self.downgrade())
        self.download.assert_not_called()
        self.assert_original()

    def test_manual_update_preserves_source(self):
        self.prepare_candidate()
        source = self.source.read_bytes()
        self.assertTrue(self.manual_update())
        self.assertEqual([], self.downloads)
        self.assertEqual(source, self.source.read_bytes())
        self.assert_updated('manual')

    def test_failed_manual_extraction(self):
        extract = self.prepare_candidate()
        extract.return_value = False, 'incomplete extraction'
        source = self.source.read_bytes()
        self.assertFalse(self.manual_update())
        self.assert_original()
        self.assertEqual(source, self.source.read_bytes())
        self.assertFalse(self.pkg.manual_update)
        self.assertIsNone(self.pkg.local_file_path)

    def test_corrupt_downgrade_preserves_installation(self):
        self.assertFalse(self.downgrade())
        self.assert_original()

    def test_failed_download(self):
        self.download.side_effect = SourceError('fixture failed download')
        self.assertFalse(self.upgrade())
        self.assert_original()

    def test_cancel_before_publication(self):
        self.prepare_candidate()
        self.watcher.should_stop.return_value = True
        self.assertFalse(self.upgrade())
        self.assert_original()

    def test_publication_errors_restore_previous_files(self):
        self.prepare_candidate()
        replace = os.replace
        for target in (self.icon, self.desktop, self.metadata, self.image):
            def fail_once(src, dst):
                if dst == target and (src.suffix == '.new' or src.name == 'image'):
                    raise OSError('injected publication failure')
                replace(src, dst)

            with self.subTest(target=target), patch.object(os, 'replace', side_effect=fail_once):
                self.assertFalse(self.upgrade())
                self.assert_original()

    def test_missing_integration_files_stay_absent_on_failure(self):
        self.prepare_candidate()
        self.icon.unlink()
        self.desktop.unlink()
        replace = os.replace

        def fail_commit(src, dst):
            if dst == self.image:
                raise OSError('injected commit failure')
            replace(src, dst)

        with patch.object(os, 'replace', side_effect=fail_commit):
            self.assertFalse(self.upgrade())
        self.assertFalse(self.icon.exists())
        self.assertFalse(self.desktop.exists())
        self.assertEqual(self.original[self.metadata], self.metadata.read_bytes())

    def interrupt_publication(self, after_commit):
        self.prepare_candidate()
        child = os.fork()
        if child == 0:
            replace = os.replace

            def interrupt(src, dst):
                if dst == self.image and not after_commit:
                    os._exit(23)
                replace(src, dst)
                if dst == self.image:
                    os._exit(23)

            try:
                with patch.object(os, 'replace', side_effect=interrupt):
                    self.upgrade()
            finally:
                os._exit(1)
        _, status = os.waitpid(child, 0)
        self.assertEqual(23, os.waitstatus_to_exitcode(status))
        self.pkg, = self.manager.read_installed(None).installed

    def test_restart_before_commit_rolls_back(self):
        self.interrupt_publication(after_commit=False)
        self.assert_original()

    def test_restart_after_commit_keeps_complete_installation(self):
        self.interrupt_publication(after_commit=True)
        self.assert_updated('2')

    def test_unexpected_symlink_target_is_preserved(self):
        self.prepare_candidate()
        self.link.unlink()
        self.link.symlink_to(self.metadata)
        self.assertFalse(self.upgrade())
        self.assertEqual(self.metadata, self.link.resolve())
        self.assertEqual(self.original[self.metadata], self.metadata.read_bytes())
        self.assertEqual(self.original[self.image], self.image.read_bytes())

    def test_legacy_metadata_with_no_install_dir_or_symlink(self):
        self.prepare_candidate()
        previous = json.loads(self.metadata.read_text())
        del previous['install_dir'], previous['symlink']
        self.metadata.write_text(json.dumps(previous))
        self.link.unlink()
        self.pkg, = self.manager.read_installed(None).installed
        self.pkg.update = True
        self.pkg.latest_version = '2'
        self.pkg.update_candidate = self.update_source, self.new_release, self.new_asset
        self.assertTrue(self.upgrade())
        self.assertEqual('2', self.manager.read_installed(None).installed[0].version)
        self.assertEqual(self.source.read_bytes(), self.image.read_bytes())
        self.assertIsNone(self.pkg.symlink)
        self.assertFalse(self.link.exists())

    def test_update_preserves_legacy_command_link_to_appimage_without_extension(self):
        self.prepare_candidate()
        executable = self.image.with_suffix('')
        self.image.rename(executable)
        executable.write_bytes(image_bytes())
        self.image = executable
        self.link.unlink()
        self.link.symlink_to(executable)

        self.assertEqual(str(executable), self.manager._launch_path(self.pkg))
        self.assertTrue(self.upgrade())
        self.assert_updated('2')

    def test_delayed_cache_write_cannot_restore_old_version(self):
        self.prepare_candidate()
        stale, = self.manager.read_installed(None).installed
        self.assertTrue(self.upgrade())
        self.manager.cache_to_disk(stale, b'old icon', False)
        self.assert_updated('2')

    def keep_rule(self, rule):
        self.update_source = UpdateSource('github_releases', 'example/demo', asset_glob=rule, repository_id=8)
        self.pkg.update_source = self.update_source
        self.pkg.current_release = select_current(self.update_source, self.old_release, self.old_asset)
        self.pkg.update_candidate = None
        self.pkg.update = False
        self.metadata.write_text(json.dumps(self.pkg.get_data_to_cache()))
        self.original[self.metadata] = self.metadata.read_bytes()

    def renamed_release(self):
        assets = (
            Artifact('21', 'Renamed-2-x86_64.AppImage',
                     'https://github.com/example/demo/releases/download/2/Renamed-2-x86_64.AppImage'),
            Artifact('22', 'Renamed-GTK-2-x86_64.AppImage',
                     'https://github.com/example/demo/releases/download/2/Renamed-GTK-2-x86_64.AppImage'),
        )
        return Release('2', '2', self.new_release.published_at, assets)

    def test_update_alongside_import_pin_and_temporary_failure(self):
        from dylathleen.api.abstract.controller import InventoryState
        self.ignored.write_text('')
        for name, source in [('Local', None), ('Pinned', UpdateSource(
                'https', 'https://example.org/Demo.AppImage', expected_sha256='a' * 64).to_dict())]:
            folder = self.live.parent / name
            folder.mkdir()
            (folder / 'data.json').write_text(json.dumps(dict(name=name, version='1', imported=True,
                                                              update_source=source)))
        data = self.manager.read_installed(None, internet_available=True)
        self.assertEqual(InventoryState.CHECKED, data.inventory_state)
        self.assertEqual(3, len(data.installed))
        self.assertEqual(['Demo'], [u.name for u in self.manager.list_updates(True)])
        status = self.manager.update_check_status()
        self.assertFalse(status.incomplete)
        self.assertEqual({'Local': 'unconfigured', 'Pinned': 'pinned'},
                         {i['name']: i['status'] for i in status.issues})
        self.manager.resolvers.releases.return_value = ReleaseResult((), False, problem='source_unavailable')
        self.assertEqual([], self.manager.list_updates(True))
        self.assertTrue(self.manager.update_check_status().incomplete)
        self.assertEqual(InventoryState.UNCHECKED,
                         self.manager.read_installed(None, internet_available=True).inventory_state)

    def test_missing_validator_is_unsupported_but_invalid_source_is_an_error(self):
        self.ignored.write_text('')
        meta = dict(name='Local', version='1', imported=True, update_source={
            'kind': 'https', 'location': 'https://example.org/demo.AppImage'})
        self.metadata.write_text(json.dumps(meta))
        self.manager.resolvers.releases.return_value = ReleaseResult((), True, problem='source_unversioned')
        self.manager.list_updates(True)
        status = self.manager.update_check_status()
        self.assertFalse(status.incomplete)
        self.assertEqual('unsupported', status.issues[0]['status'])
        meta['update_source'] = {'kind': 'https'}
        self.metadata.write_text(json.dumps(meta))
        self.manager.list_updates(True)
        self.assertTrue(self.manager.update_check_status().incomplete)
        self.assertEqual('source_invalid', self.manager.update_check_status().issues[0]['reason'])

    def test_update_skips_unrelated_publications_and_preserves_current_build_checks(self):
        self.keep_rule('Demo-{tag}-x86_64.AppImage')
        self.ignored.write_text('')
        sdk = replace(self.new_release, tag='tools', id='4', artifacts=())
        arm = replace(self.new_release, tag='arm', id='3',
                      artifacts=(replace(self.new_asset, name='Demo-arm64.AppImage'),))
        for release, updates, problem in (
                (self.old_release, [], None),
                (self.new_release, ['2'], None),
                (replace(self.old_release, artifacts=(replace(self.old_asset, id='replaced'),)),
                 [], 'source_republished'),
                (replace(self.new_release, artifacts=(replace(self.new_asset, name='Other.AppImage'),)),
                 [], 'source_review')):
            with self.subTest(release=release):
                self.manager.resolvers.releases.return_value = ReleaseResult((sdk, arm, release), True, 8)
                self.assertEqual(updates, [u.version for u in self.manager.list_updates(True)])
                status = self.manager.update_check_status()
                self.assertEqual(bool(problem), status.incomplete)
                self.assertEqual(bool(problem), status.review_required)
                self.assertEqual([problem] if problem else [], [i['reason'] for i in status.issues])
                self.manager.resolvers.releases.assert_called_with(self.update_source, online=True, for_update=True)
        self.download.assert_not_called()
        self.assertEqual(self.original[self.metadata], self.metadata.read_bytes())

    def test_incomplete_or_exhausted_release_search_is_not_a_variant_review(self):
        self.keep_rule('Demo-{tag}-x86_64.AppImage')
        self.ignored.write_text('')
        for releases, problem in (
                ((), 'source_no_appimage'),
                ((replace(self.new_release, artifacts=()),), 'source_no_appimage'),
                ((replace(self.new_release, assets_incomplete=True), self.old_release), 'source_invalid_response'),
                ((replace(self.new_release, artifacts=(), assets_incomplete=True), self.old_release),
                 'source_invalid_response')):
            with self.subTest(releases=releases):
                self.manager.resolvers.releases.return_value = ReleaseResult(releases, True, 8)
                self.assertFalse(self.manager.list_updates(True))
                status = self.manager.update_check_status()
                self.assertTrue(status.incomplete)
                self.assertFalse(status.review_required)
                self.assertEqual(problem, status.issues[0]['reason'])
        self.download.assert_not_called()
        self.assertEqual(self.original[self.metadata], self.metadata.read_bytes())

    def test_new_release_without_saved_variant_requires_review_and_never_falls_back(self):
        self.keep_rule('Demo-{version}-x86_64.AppImage')
        self.ignored.write_text('')
        self.manager.resolvers.releases.return_value = ReleaseResult((self.renamed_release(), self.old_release), True, 8)

        self.assertEqual([], self.manager.list_updates(True))
        self.assertTrue(self.manager.update_check_status().incomplete)
        self.assertTrue(self.manager.update_check_status().review_required)
        installed, = self.manager.read_installed(None, internet_available=True).installed
        self.assertEqual('source_review', installed.source_problem)
        self.assertFalse(installed.update)
        self.assertEqual(self.original[self.metadata], self.metadata.read_bytes())
        self.download.assert_not_called()

    def test_ambiguous_update_does_not_choose_or_modify_any_asset(self):
        self.keep_rule('Renamed*-{version}-x86_64.AppImage')
        self.manager.resolvers.releases.return_value = ReleaseResult((self.renamed_release(), self.old_release), True, 8)
        self.manager._check_updates(self.pkg, online=True)
        self.assertEqual('source_review', self.pkg.source_problem)
        self.assertIsNone(self.pkg.update_candidate)
        self.assertFalse(self.pkg.update)
        self.assert_original()

    def choose_renamed(self, proceed):
        release = self.renamed_release()
        self.manager.resolvers.releases.return_value = ReleaseResult((release, self.old_release), True, 8)

        def confirm(components, body, **kwargs):
            select = components[0].components[0]
            if 'x86-64' in select.options[0].label:
                self.assertIn('https://github.com/example/demo', body)
                self.assertEqual(['Renamed-2-x86_64.AppImage · 2 · x86-64',
                                  'Renamed-GTK-2-x86_64.AppImage · 2 · x86-64'],
                                 [option.label for option in select.options])
                select.value = select.options[1]
                return proceed
            return True

        self.watcher.request_confirmation.side_effect = confirm
        with patch.object(controller.artifact, 'probe_x86_64') as probe:
            result = self.manager.install_release(self.pkg, None, self.watcher)
        self.assertEqual(2, probe.call_count)
        return result

    def test_cancelled_variant_review_preserves_installed_source(self):
        self.keep_rule('Demo-{version}-x86_64.AppImage')
        self.assertFalse(self.choose_renamed(False))
        self.download.assert_not_called()
        self.assert_original()

    def test_confirmed_variant_review_persists_new_narrow_rule(self):
        self.keep_rule('Demo-{version}-x86_64.AppImage')
        self.prepare_candidate()
        self.assertTrue(self.choose_renamed(True))
        self.assert_updated('2')
        data = json.loads(self.metadata.read_text())
        self.assertEqual('Renamed-GTK-{tag}-x86_64.AppImage', data['update_source']['asset_glob'])
        self.assertEqual('example/demo', data['update_source']['location'])
        self.assertEqual('stable', data['update_source']['channel'])
        self.assertEqual('22', data['current_release']['artifact_id'])

    def test_downgrade_with_changed_filename_requires_confirmation(self):
        self.keep_rule('Demo-{version}-x86_64.AppImage')
        changed = Artifact('05', 'Earlier-0.9-x86_64.AppImage', self.older_asset.url)
        old = Release('0.9', '0.9', self.older_release.published_at, (changed,))
        self.manager.resolvers.releases.return_value = ReleaseResult((self.old_release, old), True, 8)
        self.watcher.request_confirmation.return_value = False
        with patch.object(controller.artifact, 'probe_x86_64'):
            self.assertFalse(self.downgrade())
        self.watcher.request_confirmation.assert_called_once()
        self.assertIn('Installed: 1. Target: 0.9.', self.watcher.request_confirmation.call_args.kwargs['body'])
        self.download.assert_not_called()
        self.assert_original()

        self.prepare_candidate()
        self.watcher.request_confirmation.return_value = True
        with patch.object(controller.artifact, 'probe_x86_64'):
            self.assertTrue(self.downgrade())
        self.assert_updated('0.9')
        self.assertEqual('Earlier-{tag}-x86_64.AppImage',
                         json.loads(self.metadata.read_text())['update_source']['asset_glob'])

    def legacy_metadata(self, repository='https://github.com/example/demo'):
        data = self.pkg.get_data_to_cache()
        del data['update_source'], data['current_release']
        data['repository'] = repository
        data['categories'] = ['Utility']
        data['custom_launch_field'] = '--existing-option'
        self.metadata.write_text(json.dumps(data))
        self.ignored.write_text('')
        return data

    def test_legacy_migration_keeps_files_and_pins_the_exact_publisher(self):
        old = self.legacy_metadata()
        old['github'] = old.pop('repository')
        self.metadata.write_text(json.dumps(old))
        offline, = self.manager.read_installed(None, internet_available=False).installed
        self.assertIsNone(offline.update_source)
        self.assertEqual(old, json.loads(self.metadata.read_text()))
        self.manager.resolvers.releases.assert_not_called()

        online, = self.manager.read_installed(None, internet_available=True).installed
        self.assertTrue(online.update)
        data = json.loads(self.metadata.read_text())
        for key, value in old.items():
            self.assertEqual(value, data[key])
        self.assertEqual(8, data['update_source']['repository_id'])
        self.assertEqual(self.old_asset.id, data['current_release']['artifact_id'])
        for path in (self.image, self.icon, self.desktop):
            self.assertEqual(self.original[path], path.read_bytes())
        self.assertEqual(self.image, self.link.resolve())

    def test_legacy_publisher_mismatch_requires_manual_review(self):
        data = self.legacy_metadata('https://github.com/another/demo')
        installed, = self.manager.read_installed(None, internet_available=True).installed
        self.assertEqual('source_review', installed.source_problem)
        self.assertIsNone(installed.update_source)
        self.manager.resolvers.releases.assert_not_called()
        self.assertEqual(data, json.loads(self.metadata.read_text()))

    def test_legacy_transfer_does_not_change_publisher_without_explicit_review(self):
        data = self.legacy_metadata()
        moved = replace(self.old_asset, url=self.old_asset.url.replace('/example/demo/', '/new-owner/demo/'))
        release = replace(self.old_release, artifacts=(moved,))
        self.manager.resolvers.releases.return_value = ReleaseResult((release,), True, 8,
                                                                      canonical_repository='new-owner/demo')
        installed, = self.manager.read_installed(None, internet_available=True).installed
        self.assertEqual('source_review', installed.source_problem)
        self.assertIsNone(installed.update_source)
        self.assertEqual(data, json.loads(self.metadata.read_text()))

    def test_local_install_and_removal_preserve_the_original_file(self):
        self.prepare_candidate()
        with patch.object(controller.SymlinksVerifier, 'create_symlink'):
            result = self.manager.install(AppImage(name='Independent', version='2', imported=True, manual_update=True,
                                                   local_file_path=str(self.source), i18n=self.pkg.i18n),
                                          None, None, self.watcher)
        self.assertTrue(result.success)
        installed = result.installed[0]
        data = json.loads(Path(installed.get_disk_data_path()).read_text())
        self.assertTrue(data['install_id'])
        self.assertNotIn('update_source', data)
        desktop = Path(self.manager._gen_desktop_entry_path(installed))
        self.assertIn('Categories=Game;', desktop.read_text())
        self.assert_icon(installed, Path(installed.install_dir) / 'logo.png', PNG)
        data_before = self.source.read_bytes()
        self.assertTrue(self.manager.uninstall(installed, None, self.watcher).success)
        self.assertFalse(desktop.exists())
        self.assertEqual(data_before, self.source.read_bytes())

    def test_cancelled_install_keeps_catalogue_icon_and_retry_ignores_external_resources(self):
        outside = self.source.parent / 'outside.png'
        outside.write_bytes(PNG)

        def custom(root):
            (root / 'demo.desktop').write_text('[Desktop Entry]\nType=Application\nName=Demo\nExec=demo\n'
                                               f'Icon={outside}\n')
            (root / 'demo.png').unlink()
            (root / '.DirIcon').symlink_to(outside)
            (root / 'unrelated.svg').write_bytes(SVG)

        url = 'https://appimage.github.io/database/Demo/icons/demo.png'
        pkg = AppImage(name='Demo', version='2', manual_update=True, local_file_path=str(self.source), url_icon=url)
        self.prepare_candidate()
        with patch.object(controller.SymlinksVerifier, 'create_symlink'):
            self.watcher.should_stop.return_value = True
            self.assertFalse(self.manager.install(pkg, None, None, self.watcher).success)
            self.assertIsNone(pkg.icon_path)
            self.assertEqual(url, pkg.icon_url)
            self.watcher.should_stop.return_value = False
            self.prepare_candidate(custom)
            self.assertTrue(self.manager.install(pkg, None, None, self.watcher).success)
        self.assertIsNone(pkg.icon_path)
        self.assertNotIn('icon_path', json.loads(Path(pkg.get_disk_data_path()).read_text()))
        self.assertNotIn('Icon=', Path(self.manager._gen_desktop_entry_path(pkg)).read_text())
        self.assertEqual(PNG, outside.read_bytes())

    def test_new_same_name_installation_has_independent_update_preferences(self):
        self.prepare_candidate()
        with patch.object(controller.SymlinksVerifier, 'create_symlink'):
            result = self.manager.install(AppImage(name='Demo', version='2', imported=True, manual_update=True,
                                                   local_file_path=str(self.source), i18n=self.pkg.i18n),
                                          None, None, self.watcher)
        self.assertTrue(result.success)

        current = {pkg.version: pkg for pkg in self.manager.read_installed(None).installed}
        self.assertTrue(current['1'].updates_ignored)
        self.assertFalse(current['2'].updates_ignored)
        self.manager.ignore_update(current['2'])
        self.manager.revert_ignored_update(current['1'])
        current = {pkg.version: pkg for pkg in self.manager.read_installed(None).installed}
        self.assertFalse(current['1'].updates_ignored)
        self.assertTrue(current['2'].updates_ignored)
        self.assertEqual({'Other', f'id:{current["2"].install_id}'}, set(self.ignored.read_text().splitlines()))

    def test_resume_one_of_existing_same_name_legacy_installations(self):
        other = self.live.parent / 'other-publisher'
        other.mkdir()
        (other / 'data.json').write_text(json.dumps({'name': 'Demo', 'version': '2', 'install_id': 'other'}))
        installed = self.manager.read_installed(None).installed
        self.assertTrue(all(pkg.updates_ignored for pkg in installed))

        original = next(pkg for pkg in installed if pkg.version == '1')
        self.manager.revert_ignored_update(original)
        current = {pkg.version: pkg.updates_ignored for pkg in self.manager.read_installed(None).installed}
        self.assertEqual({'1': False, '2': True}, current)
        self.assertEqual({'Other', 'id:other'}, set(self.ignored.read_text().splitlines()))

    def test_changing_channel_does_not_replace_the_installed_artifact(self):
        chosen = UpdateSource('github_releases', 'example/demo', 'prerelease',
                              'Demo-{tag}-x86_64.AppImage', repository_id=8)
        with patch.object(self.manager, '_source_form', return_value=(chosen, '')):
            self.assertTrue(self.manager.configure_source(self.pkg, None, self.watcher))
        data = json.loads(self.metadata.read_text())
        self.assertEqual('prerelease', data['update_source']['channel'])
        self.assertEqual('1', data['current_release']['release_id'])
        for path in (self.image, self.desktop, self.icon, self.ignored):
            self.assertEqual(self.original[path], path.read_bytes())
        self.download.assert_not_called()
