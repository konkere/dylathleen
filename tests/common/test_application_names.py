import gzip
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from dylathleen.commons.application_names import flatpak_names, flatpak_title, snap_title
from dylathleen.commons.icon_choices import icon_key
from dylathleen.commons.window_icons import aliases
from dylathleen.gems.flatpak.controller import FlatpakManager
from dylathleen.gems.flatpak.model import FlatpakApplication
from dylathleen.gems.snap.model import SnapApplication
from dylathleen.view.qt.view_model import PackageView
from dylathleen.view.util.translation import I18n


class ApplicationNamesTest(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        env = patch.dict('os.environ', FLATPAK_USER_DIR=str(self.root / 'user'),
                         FLATPAK_SYSTEM_DIR=str(self.root / 'system'))
        env.start()
        self.addCleanup(env.stop)
        self.locale = I18n('ru', {}, 'en', {})

    def deploy(self, app_id, name, scope='system'):
        ref = f'{app_id}/x86_64/stable'
        model = FlatpakApplication(id=app_id, name=name, installed=True, ref='app/' + ref, commit='abcd',
                                   installation=scope, branch='stable', arch='x86_64', origin='test')
        active = self.root / scope / 'app' / ref / 'abcd1234'
        active.mkdir(parents=True)
        (active.parent / 'active').symlink_to(active)
        return model, active

    @staticmethod
    def desktop(model, active, label):
        path = active / 'export/share/applications' / (model.id + '.desktop')
        path.parent.mkdir(parents=True)
        path.write_text(f'[Desktop Entry]\nType=Application\nX-Flatpak={model.id}\nName={label}\n'
                        '[Desktop Action New]\nName[ru]=Новое окно\n')
        return path

    def test_scoped_name_changes_neither_package_nor_window_identity(self):
        system, active = self.deploy('com.plexamp.Plexamp', 'Plex')
        user, other = self.deploy(system.id, 'Plex', 'user')
        self.desktop(system, active, 'Plexamp')
        self.desktop(user, other, 'Player\nName[ru]=Плеер')
        self.assertEqual('Плеер', flatpak_title(user, 'ru'))
        self.assertEqual('Player', flatpak_title(user, 'en'))
        context = Mock(i18n=self.locale)
        context.cache_factory.new.return_value.get.return_value = None
        manager = FlatpakManager(context)
        data = {k: getattr(system, k) for k in ('id', 'name', 'ref', 'arch', 'branch', 'origin', 'installation', 'commit')}
        loaded, _ = manager._map_to_model(data, True, None, internet=False)
        row = PackageView(loaded, self.locale)
        self.assertEqual('Plexamp', row.display_name)
        self.assertEqual('Plex', row.name)
        self.assertEqual('Plex', loaded.get_display_name())
        self.assertEqual(system.get_data_to_cache(), loaded.get_data_to_cache())
        self.assertEqual(aliases(system), aliases(loaded))
        self.assertEqual(icon_key(system), icon_key(loaded))
        self.assertEqual(system.get_view_identity(), loaded.get_view_identity())
        loaded, _ = manager._map_to_model(data, False, None, internet=False)
        self.assertEqual('Plex', PackageView(loaded, self.locale).display_name)

    def test_component_name_never_comes_from_the_developer_or_a_neighbour(self):
        for app_id, title, developer in (('org.gnome.gedit', 'gedit', 'The gedit team'),
                                         ('org.kde.kdenlive', 'Kdenlive', 'KDE'),
                                         ('org.avidemux.Avidemux', 'Avidemux', 'Avidemux Team')):
            with self.subTest(app_id=app_id):
                app, active = self.deploy(app_id, developer)
                path = active / 'files/share/app-info/xmls' / (app_id + '.xml.gz')
                path.parent.mkdir(parents=True)
                suffix = '' if title == 'Avidemux' else '.desktop'
                xml = (f'<components><component><id>org.example.Other</id><name>Other</name></component>'
                       f'<component><id>{app_id}{suffix}</id><name>{title}</name><name xml:lang="ru">Редактор</name>'
                       f'<developer><name>{developer}</name></developer></component></components>')
                path.write_bytes(gzip.compress(xml.encode()))
                self.assertEqual(title, flatpak_title(app, 'de'))
                self.assertEqual('Редактор', flatpak_title(app, 'ru'))
                self.assertEqual(('Редактор', developer), flatpak_names(app, 'ru'))
                for bad in (b'bad', gzip.compress(b'<broken'), gzip.compress(b' ' * 1100000)):
                    path.write_bytes(bad)
                    self.assertIsNone(flatpak_title(app, 'en'))

    def test_developer_uses_the_deployed_component_even_with_a_desktop_title(self):
        app, active = self.deploy('org.example.Editor', 'Original')
        self.desktop(app, active, 'Editor')
        path = active / 'files/share/app-info/xmls/org.example.Editor.xml.gz'
        path.parent.mkdir(parents=True)

        def metadata(fields):
            xml = f'<component><id>{app.id}</id><name>AppStream</name>{fields}</component>'
            path.write_bytes(gzip.compress(xml.encode()))

        metadata('<developer id="org.example"><name>Team</name><name xml:lang="ru">Команда</name>'
                 '<name xml:lang="pt-BR">Equipe</name></developer><developer_name>Legacy</developer_name>')
        for language, developer in (('ru_RU', 'Команда'), ('pt_BR', 'Equipe'), ('de', 'Team')):
            self.assertEqual(('Editor', developer), flatpak_names(app, language))
        metadata('<developer_name>Legacy</developer_name><developer_name xml:lang="ru">Автор</developer_name>')
        self.assertEqual(('Editor', 'Автор'), flatpak_names(app, 'ru'))
        self.assertEqual(('Editor', 'Legacy'), flatpak_names(app, 'fr'))
        metadata('<developer id="org.example"><name xml:lang="de">Entwickler</name></developer>')
        self.assertEqual(('Editor', None), flatpak_names(app, 'ru'))
        path.write_bytes(b'bad gzip')
        self.assertEqual(('Editor', None), flatpak_names(app, 'ru'))

    def test_developer_cannot_cross_deployment_or_component_boundaries(self):
        app, active = self.deploy('org.example.Player', 'Original')
        path = active / 'files/share/app-info/xmls/org.example.Player.xml.gz'
        path.parent.mkdir(parents=True)
        entry = f'<component><id>{app.id}</id><developer_name>Studio</developer_name></component>'
        path.write_bytes(gzip.compress(entry.encode()))
        self.assertEqual((None, 'Studio'), flatpak_names(app, 'en'))
        for field, change in (('installed', False), ('commit', 'ffff'), ('installation', 'user'),
                              ('branch', 'beta'), ('arch', 'i386'), ('ref', 'runtime/' + app.ref[4:]),
                              ('partial', True), ('runtime', True), ('update_component', True)):
            with self.subTest(field=field), patch.object(app, field, change):
                self.assertEqual((None, None), flatpak_names(app, 'en'))
        for xml in (entry.replace(app.id, 'org.example.Other'), f'<components>{entry}{entry}</components>',
                    '<!DOCTYPE component>' + entry, ' ' * 1100000 + entry):
            path.write_bytes(gzip.compress(xml.encode()))
            self.assertEqual((None, None), flatpak_names(app, 'en'))
        outside = self.root / 'foreign.gz'
        outside.write_bytes(gzip.compress(entry.encode()))
        path.unlink()
        path.symlink_to(outside)
        self.assertEqual((None, None), flatpak_names(app, 'en'))

    def test_stale_mismatched_and_unrelated_metadata_is_ignored(self):
        app, active = self.deploy('org.example.Editor', 'Original')
        path = self.desktop(app, active, 'Editor')
        for attr, value in (('installed', False), ('commit', 'ffff'), ('runtime', True), ('partial', True),
                            ('branch', '..'), ('ref', 'app/org.example.Other/x86_64/stable'), ('update_component', True)):
            with self.subTest(attr=attr), patch.object(app, attr, value):
                self.assertIsNone(flatpak_title(app, 'ru'))
        path.write_text(path.read_text().replace(app.id, 'org.example.Other'))
        self.assertIsNone(flatpak_title(app, 'ru'))
        external = self.root / 'other.desktop'
        external.write_text(path.read_text().replace('org.example.Other', app.id))
        path.unlink()
        path.symlink_to(external)
        self.assertIsNone(flatpak_title(app, 'ru'))

    def test_short_titles_require_matching_identifiers(self):
        for app_id, label, expected in (('org.gimp.GIMP', 'GNU Image Manipulation Program', 'GIMP'),
                                        ('org.example.ABC', 'A Better Editor', 'A Better Editor'),
                                        ('tv.plex.PlexDesktop', 'Plex', 'Plex Desktop'),
                                        ('org.example.Editor', 'Editor', 'Editor')):
            app, active = self.deploy(app_id, 'Team')
            self.desktop(app, active, label)
            self.assertEqual(expected, flatpak_title(app, 'en'))

    def test_snap_uses_only_the_main_application_of_the_same_instance(self):
        pkg = SnapApplication(name='plex-desktop', installed=True, app=True)
        path = self.root / 'plex.desktop'
        text = ('[Desktop Entry]\nType=Application\nName=Plex\n'
                'X-SnapInstanceName=plex-desktop\nX-SnapAppName=plex-desktop\n')
        path.write_text(text)
        command = {'name': pkg.name, 'desktop-file': str(path)}
        pkg.snap_commands = (command,)
        with patch('dylathleen.gems.snap.icons.DESKTOP_DIR', self.root):
            self.assertEqual('Plex Desktop', snap_title(pkg, 'ru'))
            self.assertEqual('plex-desktop', pkg.name)
            for key in ('X-SnapInstanceName', 'X-SnapAppName'):
                path.write_text(text.replace(key + '=plex-desktop', key + '=other'))
                self.assertIsNone(snap_title(pkg, 'ru'))
            path.write_text(text)
            pkg.snap_commands = (dict(command, name='auxiliary'),)
            self.assertIsNone(snap_title(pkg, 'ru'))
            pkg.snap_commands = (command, command)
            self.assertIsNone(snap_title(pkg, 'ru'))

    def test_generic_desktop_text_is_removed_only_when_the_package_confirms_the_rest(self):
        path = self.root / 'browser.desktop'
        pkg = SnapApplication(name='chromium', installed=True, app=True)
        pkg.snap_commands = ({'name': pkg.name, 'desktop-file': str(path)},)
        path.write_text('[Desktop Entry]\nType=Application\nX-SnapInstanceName=chromium\nX-SnapAppName=chromium\n'
                        'Name=Chromium Web Browser\nGenericName=Web Browser\nName[ru]=Веб-браузер Chromium\n'
                        'GenericName[ru]=Веб-браузер\nName[fr]=Chromium Beta Web Browser\nGenericName[fr]=Web Browser\n'
                        'Name[de]=Chromium [Snap]\n')
        with patch('dylathleen.gems.snap.icons.DESKTOP_DIR', self.root):
            self.assertEqual('Chromium', snap_title(pkg, 'ru'))
            self.assertEqual('Chromium', snap_title(pkg, 'en'))
            self.assertEqual('Chromium', snap_title(pkg, 'de'))
            self.assertEqual('Chromium Beta Web Browser', snap_title(pkg, 'fr'))
