import errno
import json
import os
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QImage

from dylathleen.commons import menu_files
from dylathleen.commons.icon_choices import IconChoices
from dylathleen.commons.menu_entries import MenuError
from dylathleen.commons.window_files import DirectoryError, Overrides, folder, journal, theme, themes
from dylathleen.commons.window_icons import Issue
from tests.common.test_icon_choices import image


class WindowFilesTest(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        env = patch.dict(os.environ, HOME=temp.name, XDG_DATA_HOME=str(self.root / 'data'))
        env.start()
        self.addCleanup(env.stop)
        self.store = IconChoices()
        context = self.store._directory(create=True, write=True)
        self.fd = context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)
        self.files = Overrides(self.fd, 'key')
        self.path = folder('16') / 'Demo.png'
        self.large = folder('32') / self.path.name

    def publish(self, color=Qt.red):
        self.files.publish('Demo', 'binding', str(color), image(color))

    def test_publish_replace_restart_and_reset(self):
        self.publish()
        for size in (16, 32):
            path = folder(str(size)) / self.path.name
            self.assertEqual(size, QImage(str(path)).width())
            self.assertEqual(Qt.red, QImage(str(path)).pixelColor(0, 0))
        self.files = Overrides(self.fd, 'key')
        self.publish(Qt.green)
        self.assertEqual(Qt.green, QImage(str(self.path)).pixelColor(0, 0))
        with self.assertRaises(MenuError):
            Overrides(self.fd, 'other').publish('Demo', 'binding', 'other', image())
        Overrides(self.fd, 'key').withdraw()
        self.assertFalse(self.path.exists() or self.large.exists())

    def test_edited_or_replaced_file_survives_even_if_identical(self):
        self.publish()
        replacement = self.root / 'foreign'
        replacement.write_bytes(self.path.read_bytes())
        replacement.replace(self.path)
        self.large.write_bytes(b'changed')
        with self.assertRaises(MenuError):
            self.publish(Qt.blue)
        with self.assertRaises(MenuError):
            self.files.withdraw()
        self.assertTrue(self.path.exists())
        self.assertEqual(b'changed', self.large.read_bytes())

    def test_symlink_and_hardlink_cannot_redirect_changes(self):
        theme().parent.mkdir(parents=True)
        theme().symlink_to(self.root)
        with self.assertRaises(OSError):
            self.publish()
        self.assertFalse((self.root / '16x16').exists())
        theme().unlink()
        self.publish()
        os.link(self.path, self.root / 'other')
        self.large.unlink()
        self.large.symlink_to(self.root / 'missing')
        with self.assertRaises(MenuError):
            self.files.withdraw()
        self.assertTrue(self.large.is_symlink() and self.path.exists())

    def test_xattr_required_before_publication(self):
        with patch('os.setxattr', side_effect=OSError(errno.ENOTSUP, 'unsupported')):
            with self.assertRaises(OSError):
                self.publish()
        self.assertFalse(self.path.exists())

    def test_recover_before_and_after_atomic_switch(self):
        self.publish()
        with patch.object(menu_files, '_rename', side_effect=OSError()):
            with self.assertRaises(OSError):
                self.publish(Qt.blue)
        self.files = Overrides(self.fd, 'key')
        self.assertEqual(Qt.red, QImage(str(self.path)).pixelColor(0, 0))
        with patch.object(self.files, '_recover', side_effect=OSError()):
            with self.assertRaises(OSError):
                self.publish(Qt.blue)
        self.files = Overrides(self.fd, 'key')
        self.assertEqual(Qt.blue, QImage(str(self.path)).pixelColor(0, 0))
        self.files.withdraw()
        self.assertFalse(self.path.exists() or self.large.exists())

    def test_interrupted_switch_followed_by_foreign_edit(self):
        with patch.object(self.files, '_recover', side_effect=OSError()):
            with self.assertRaises(OSError):
                self.publish()
        self.path.write_bytes(b'foreign')
        with self.assertRaises(MenuError):
            Overrides(self.fd, 'key')
        self.assertEqual(b'foreign', self.path.read_bytes())


class WindowSyncTest(TestCase):
    def setUp(self):
        from collections import defaultdict
        from dylathleen.commons import window_icons
        from dylathleen.commons.icon_choices import icon_key
        from dylathleen.gems.bin.model import BinApplication

        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        env = patch.dict(os.environ, HOME=temp.name, XDG_DATA_HOME=str(self.root / 'data'),
                         XDG_CONFIG_HOME=str(self.root / 'config'), XDG_DATA_DIRS=str(self.root / 'lower'),
                         BIN_CONFIG=str(self.root / 'registry'))
        env.start()
        self.addCleanup(env.stop)
        self.store = IconChoices()
        exe = self.root / 'Demo'
        exe.write_bytes(b'fixture')
        exe.chmod(0o700)
        entry = dict(path=str(exe), url='https://github.com/user/tool/releases/tag/1')
        (self.root / 'registry').write_text(json.dumps({'bins': {str(exe): entry}}))
        self.model = BinApplication(str(exe), entry, False, defaultdict(str))
        self.key = icon_key(self.model)
        self.window = dict(instance='Demo', group='DemoClass', pid=10, normal=True, fallback=True)
        self.windows = [self.window]
        self.path = folder('32') / 'Demo.png'
        self.sync = lambda **kw: window_icons.sync(self.store, self.model, **kw)
        pid = patch('dylathleen.commons.window_target.Target.owns', lambda target, pid: pid == 10)
        pid.start()
        self.addCleanup(pid.stop)
        probe = patch.object(window_icons, 'probe', side_effect=self.inspect)
        self.probe = probe.start()
        self.addCleanup(probe.stop)

    def inspect(self, name=''):
        paths = {size: str(folder(size) / (name + '.png')) for size in ('16', '32')
                 if (folder(size) / (name + '.png')).is_file()}
        return dict(windows=self.windows, paths=paths)

    def save(self, color=Qt.red):
        return self.store.save(self.key, image(color), 'file', 'deleted.png')

    def check_worker(self, *answers, reset=False, periodic=False, neighbour=False):
        from dylathleen.session import feedback
        from dylathleen.view.qt.application_icons import _WindowCheck

        result = Mock()
        models = {self.key: self.model}
        if neighbour:
            models['other'] = self.model
        check = _WindowCheck(self.store, models, result, None if periodic else self.key)
        check.resetting = reset
        replies = iter(answers)

        def receive(size):
            answer = next(replies, answers[-1])
            if isinstance(answer, Exception):
                raise answer
            return json.dumps(answer() if callable(answer) else answer).encode()

        with patch.object(feedback, 'Scope') as scope, patch.object(check.cancelled, 'wait', return_value=False):
            scope.return_value.connect.return_value.__enter__.return_value.recv.side_effect = receive
            check.run()
        result.emit.assert_called_once()
        return result.emit.call_args.args[1]

    def closed_report(self):
        from dylathleen.session.feedback import choice_token
        digest = self.store.load(self.key)[0].digest
        return dict(owner='first', closed=[choice_token(self.key, digest)], windows={}, pending=False,
                    truncated=False, errors=[], wm=2, xres=True)

    def test_missing_or_unresolved_owner_never_starts_gtk(self):
        choice = self.save()
        report = self.closed_report()
        row = dict(reason='eligible', key=self.key, digest=choice.digest, icon='direct')
        for answer in (TimeoutError(), ConnectionResetError(), {}, dict(report, pending=True),
                       dict(report, truncated=True), dict(report, errors=['bin']), dict(report, wm=None),
                       dict(report, xres=False), dict(report, windows={'7': dict(row, digest='old')}),
                       dict(report, closed=[]), dict(report, owner=None), dict(report, closed=['stale'])):
            with self.subTest(answer=answer):
                self.assertEqual('blocked', self.check_worker(answer))
        direct = dict(report, windows={'7': row}, closed=[])
        self.assertEqual('direct', self.check_worker(TimeoutError(), ConnectionResetError(), direct))
        self.assertEqual('direct', self.check_worker(dict(report, pending=True), direct))
        self.probe.assert_not_called()
        self.assertFalse((self.store.directory / journal(self.key)).exists())
        self.assertFalse(any((folder(s) / 'Demo.png').exists() for s in ('16', '32')))

    def test_closed_owner_refreshes_known_name_only_and_reset_needs_no_owner(self):
        self.save()
        self.assertEqual('blocked', self.check_worker(self.closed_report()))
        self.assertFalse(self.path.exists())
        self.assertEqual('ready', self.sync())
        self.windows.clear()
        self.save(Qt.green)
        report = self.closed_report()
        for late in (TimeoutError(), dict(report, owner='restarted'), dict(report, pending=True)):
            self.assertEqual('blocked', self.check_worker(report, late))
            self.assertEqual(Qt.red, QImage(str(self.path)).pixelColor(0, 0))
        self.assertEqual('ready', self.check_worker(dict(report, owner='restarted'), periodic=True))
        self.assertEqual(Qt.green, QImage(str(self.path)).pixelColor(0, 0))
        self.store.reset(self.key)
        self.assertIsNone(self.check_worker({}, periodic=True))
        self.assertFalse(self.path.exists() or (self.store.directory / journal(self.key)).exists())

    def test_owner_lost_after_publication_withdraws_both_sizes(self):
        self.save()
        self.assertEqual('ready', self.sync())
        self.windows.clear()
        self.save(Qt.green)
        report = self.closed_report()
        self.assertEqual('blocked', self.check_worker(report, report, ConnectionResetError()))
        self.assertFalse(any((folder(s) / 'Demo.png').exists() for s in ('16', '32')))
        self.assertFalse((self.store.directory / journal(self.key)).exists())

    def test_closed_answer_does_not_override_name_or_launcher_conflicts(self):
        self.save()
        self.assertEqual('ready', self.sync())
        self.windows.clear()
        self.assertEqual('multiple', self.check_worker(self.closed_report(), neighbour=True))
        self.assertFalse(self.path.exists())
        for path in (self.root / 'lower/applications/a.desktop', self.root / 'config/xfce4/panel/launcher-1/a.desktop'):
            self.windows.append(self.window)
            self.assertEqual('ready', self.sync())
            self.windows.clear()
            path.parent.mkdir(parents=True)
            data = '[Desktop Entry]\nIcon=Demo\n'
            path.write_text(data)
            self.assertEqual(Issue('consumer', path), self.check_worker(self.closed_report()))
            self.assertEqual(data, path.read_text())
            self.assertFalse(self.path.exists())
            path.unlink()

    def test_late_answer_cannot_replay_selection_after_change_or_reset(self):
        self.save()
        self.assertEqual('ready', self.sync())
        self.windows.clear()
        report = self.closed_report()

        def change():
            self.save(Qt.green)
            return report

        def reset():
            self.store.reset(self.key)
            return current

        self.assertEqual('blocked', self.check_worker(change))
        self.assertEqual(Qt.red, QImage(str(self.path)).pixelColor(0, 0))
        current = self.closed_report()
        self.assertIsNone(self.check_worker(reset))
        self.assertFalse(self.path.exists() or (self.store.directory / journal(self.key)).exists())
        self.save(Qt.blue)
        self.assertEqual('blocked', self.check_worker({}, reset=True))
        self.assertFalse(self.path.exists())

    def shared_parent(self):
        # A private TMPDIR would hide the group-write bit from the directory walk.
        temp = TemporaryDirectory(dir='/tmp')
        self.addCleanup(temp.cleanup)
        home = Path(temp.name)
        self.local = home / '.local'
        self.data = self.local / 'share'
        self.data.mkdir(parents=True, mode=0o700)
        self.local.chmod(0o775)
        home.chmod(0o750)
        os.environ.update(HOME=str(home), XDG_DATA_HOME=str(self.data))
        self.store = IconChoices()
        self.receipt = self.store.directory / journal(self.key)
        self.primary, self.alternate = themes()
        self.copies = [folder(size, self.alternate) / 'Demo.png' for size in ('16', '32')]
        self.save()

        def lookup(name=''):
            paths = {}
            for size in ('16', '32'):
                for root in themes():
                    path = folder(size, root) / (name + '.png')
                    if path.is_file():
                        paths[size] = str(path)
            return dict(windows=self.windows, paths=paths)

        self.probe.side_effect = lookup

    def test_shared_parent_uses_one_root_through_restart_replacement_and_reset(self):
        self.shared_parent()
        result = self.sync()
        self.assertEqual(('alternate', self.alternate), (result.code, result.path))
        self.assertIn(str(self.local), result.details)
        self.assertIn('0775', result.details)
        self.assertEqual(str(self.alternate), json.loads(self.receipt.read_text())['root'])
        self.assertEqual(0o775, self.local.stat().st_mode & 0o777)
        self.assertEqual([16, 32], [QImage(str(p)).width() for p in self.copies])
        self.assertEqual(result, self.sync())
        self.local.chmod(0o755)
        self.windows.clear()
        self.save(Qt.green)
        self.assertEqual('alternate', self.sync().code)
        for path in self.copies:
            self.assertEqual(Qt.green, QImage(str(path)).pixelColor(0, 0))
        self.assertFalse(self.primary.exists())
        self.store.reset(self.key)
        self.assertIsNone(self.sync())
        self.assertFalse(any(p.exists() for p in (*self.copies, self.receipt)))

    def test_existing_primary_journal_never_moves_to_a_second_root(self):
        self.shared_parent()
        self.local.chmod(0o755)
        self.assertEqual('ready', self.sync())
        before = self.receipt.read_bytes()
        self.local.chmod(0o775)
        result = self.sync()
        self.assertEqual(('writable', self.local), (result.code, result.path))
        self.assertFalse(self.alternate.exists())
        self.assertEqual(before, self.receipt.read_bytes())
        self.local.chmod(0o755)
        self.assertEqual('ready', self.sync())
        self.store.reset(self.key)
        self.assertIsNone(self.sync())

    def test_shared_parent_requires_private_store_and_safe_alternate(self):
        self.shared_parent()
        self.data.chmod(0o755)
        self.assertEqual('writable', self.sync().code)
        self.data.chmod(0o700)
        self.local.chmod(0o777)
        self.assertEqual('writable', self.sync().code)
        self.local.chmod(0o775)
        self.alternate.parent.mkdir(mode=0o700)
        self.alternate.parent.chmod(0o775)
        result = self.sync()
        self.assertEqual(('writable', self.alternate.parent), (result.code, result.path))
        self.alternate.parent.rmdir()
        self.alternate.parent.symlink_to(self.data)
        result = self.sync()
        self.assertEqual(('directory', self.alternate.parent), (result.code, result.path))
        self.assertFalse(self.receipt.exists() or self.primary.exists() or self.alternate.exists())

    def test_sticky_parent_and_private_home_still_allow_primary(self):
        self.shared_parent()
        self.local.chmod(0o1775)
        self.assertEqual('ready', self.sync())
        self.local.parent.chmod(0o700)
        self.local.chmod(0o775)
        self.assertEqual('ready', self.sync())
        self.assertFalse(self.alternate.exists())

    def test_unwritable_second_directory_reports_path_and_rolls_back_first(self):
        self.shared_parent()
        directory = self.copies[1].parent
        directory.mkdir(parents=True, mode=0o500)
        # Isolate the leaf denial even when the login umask is 0002.
        for parent in (self.alternate.parent, self.alternate, directory.parent):
            parent.chmod(0o755)
        self.addCleanup(directory.chmod, 0o700)
        result = self.sync()
        self.assertEqual(('directory', directory), (result.code, result.path))
        self.assertIn('0500', result.details)
        self.assertFalse(any(p.exists() for p in (*self.copies, self.receipt)))

    def test_alternate_rollback_if_gtk_does_not_confirm_both_sizes(self):
        self.shared_parent()
        lookup = self.probe.side_effect

        def incomplete(name=''):
            state = lookup(name)
            state['paths'].pop('32', None)
            return state

        self.probe.side_effect = incomplete
        self.assertEqual('theme', self.sync())
        self.assertFalse(any(p.exists() for p in (*self.copies, self.receipt)))
        self.assertFalse(self.primary.exists())

    def test_alternate_cleanup_lists_only_the_journalled_root(self):
        from dylathleen.commons.icon_cleanup import plan

        self.shared_parent()
        self.assertEqual('alternate', self.sync().code)
        cleanup = plan(self.model)
        self.assertTrue(cleanup.enabled)
        self.assertEqual(set(map(str, self.copies)), set(cleanup.resources[1:]))
        self.assertTrue(cleanup.apply())
        self.assertFalse(any(p.exists() for p in (*self.copies, self.receipt)))

    def test_failed_mark_on_second_size_rolls_back_first_size(self):
        self.shared_parent()
        mark = menu_files.mark

        def fail_second(*args):
            if self.copies[0].exists():
                raise OSError(errno.ENOTSUP, 'unsupported')
            return mark(*args)

        with patch.object(menu_files, 'mark', side_effect=fail_second):
            self.assertEqual('conflict', self.sync())
        self.assertFalse(any(p.exists() for p in (*self.copies, self.receipt)))
        self.assertIsNotNone(self.store.load(self.key)[0])

    def test_foreign_owner_in_alternate_path_is_reported(self):
        self.shared_parent()
        self.alternate.parent.mkdir()
        inode = self.alternate.parent.stat().st_ino
        fstat = os.fstat

        def foreign(fd):
            info = fstat(fd)
            if info.st_ino == inode:
                return os.stat_result((*info[:4], os.geteuid() + 1, *info[5:]))
            return info

        with patch('os.fstat', side_effect=foreign):
            result = self.sync()
        self.assertEqual(('owner', self.alternate.parent), (result.code, result.path))
        self.assertFalse(self.receipt.exists() or self.alternate.exists())

    def test_acl_write_mask_does_not_relax_path_checks(self):
        self.shared_parent()
        if not shutil.which('setfacl'):
            self.skipTest('setfacl unavailable')
        self.local.chmod(0o755)
        for value in ('m::rwx', f'g:{os.getegid()}:rwx'):
            result = subprocess.run(['setfacl', '-m', value, str(self.local)], capture_output=True)
            if result.returncode:
                self.skipTest('test filesystem does not support POSIX ACLs')
            self.assertEqual('alternate', self.sync().code)
            self.assertFalse(self.primary.exists())
            self.store.reset(self.key)
            self.assertIsNone(self.sync())
            self.save()

    def test_alternate_preserves_other_consumers_and_foreign_files(self):
        self.shared_parent()
        pin = self.root / 'config/xfce4/panel/launcher-1/pin.desktop'
        pin.parent.mkdir(parents=True)
        pin.write_text(f'[Desktop Entry]\nIcon={self.copies[1]}\n')
        self.assertEqual(Issue('consumer', pin), self.sync())
        pin.unlink()
        self.assertEqual('alternate', self.sync().code)
        self.copies[0].write_bytes(b'changed')
        self.store.reset(self.key)
        self.assertEqual('conflict', self.sync())
        self.assertEqual(b'changed', self.copies[0].read_bytes())
        self.assertFalse(self.copies[1].exists())

    def test_alternate_journal_cannot_redirect_recovery(self):
        self.shared_parent()
        with self.store._directory(write=True) as fd:
            item = Overrides(fd, self.key)
            with patch.object(item, '_recover', side_effect=OSError()), self.assertRaises(OSError):
                item.publish('Demo', 'binding', 'red', image())
            original = self.receipt.read_bytes()
            for record in ('root', 'pending'):
                data = json.loads(original)
                if record == 'root':
                    data['root'] = str(self.root / 'unrelated')
                else:
                    data['pending']['folder'] = str(folder('16'))
                self.receipt.write_text(json.dumps(data))
                with self.assertRaises(MenuError):
                    Overrides(fd, self.key)
            self.receipt.write_bytes(original)
            Overrides(fd, self.key).withdraw()
        self.assertFalse(any(p.exists() for p in (*self.copies, self.receipt)))

    def test_replaced_store_is_not_a_valid_journal_destination(self):
        self.shared_parent()
        with self.store._directory(write=True) as fd:
            item = Overrides(fd, self.key)
            self.store.directory.rename(self.local / 'original')
            self.store.directory.mkdir(mode=0o700, parents=True)
            with self.assertRaises(DirectoryError):
                item.publish('Demo', 'binding', 'red', image())
        self.assertFalse(any(p.exists() for p in (*self.copies, self.receipt)))

    def test_wait_then_apply_replace_while_closed_and_reset(self):
        self.assertIsNone(self.sync())
        self.probe.assert_not_called()
        self.assertFalse(theme().exists())
        self.save()
        self.windows.clear()
        self.assertEqual('waiting', self.sync())
        self.assertFalse(theme().exists())
        self.windows.append(self.window)
        self.assertEqual('ready', self.sync())
        self.windows.clear()
        self.save(Qt.green)
        self.assertEqual('ready', self.sync())
        self.assertEqual(Qt.green, QImage(str(self.path)).pixelColor(0, 0))
        self.store.reset(self.key)
        self.assertIsNone(self.sync())
        self.assertFalse(self.path.exists())

    def test_flatpaks_with_same_label_and_distinct_window_names(self):
        from dylathleen.commons.icon_choices import icon_key
        from dylathleen.commons.window_icons import aliases
        from dylathleen.commons.window_target import Target
        from dylathleen.gems.flatpak.model import FlatpakApplication

        def app(app_id, scope='system'):
            return FlatpakApplication(id=app_id, name='Plex', installation=scope, arch='x86_64',
                                      branch='stable', origin='flathub', installed=True)

        self.model = app('com.plexamp.Plexamp')
        self.key = icon_key(self.model)
        self.save()
        desktop = aliases(app('tv.plex.PlexDesktop'))
        self.assertEqual({'plex'}, aliases(self.model) & desktop)
        self.windows = [dict(self.window, instance='plexamp', group='Plexamp'),
                        dict(self.window, instance='plexdesktop', group='PlexDesktop', pid=9)]
        path = folder('32') / 'plexamp.png'
        with patch('dylathleen.commons.window_icons.identify', return_value=Target('flatpak', self.root / 'Demo')):
            self.assertEqual('ready', self.sync(neighbours=desktop))
            self.assertTrue(path.exists())
            self.assertEqual('multiple', self.sync(neighbours=aliases(app(self.model.id, 'user'))))
            self.assertFalse(path.exists())
            self.windows[0]['instance'] = 'plex'
            self.assertEqual('multiple', self.sync(neighbours=desktop))
            self.assertFalse((folder('32') / 'plex.png').exists())

    def test_deployment_binary_requires_xres_owner_matching_group_and_executable(self):
        from dylathleen.commons.window_target import Target
        from dylathleen.gems.flatpak.model import FlatpakApplication
        from dylathleen.commons.icon_choices import icon_key

        self.model = FlatpakApplication(id='tv.plex.PlexDesktop', name='Plex', installation='system',
                                        arch='x86_64', branch='stable', origin='flathub', installed=True)
        self.key = icon_key(self.model)
        self.save()
        (self.root / 'data').mkdir()  # Keep the mock deployment mtime stable during GTK publication.
        binary = self.root / 'bin/plex-bin'
        binary.parent.mkdir()
        binary.write_bytes(b'fixture')
        binary.chmod(0o755)
        target = Target('flatpak', self.root, label='Plex')
        flat = dict(self.window, instance='plex-bin', group='Plex')
        snap = dict(self.window, instance='Plex', group='Plex', pid=9)
        path = folder('32') / 'plex-bin.png'
        with (patch('dylathleen.commons.window_icons.identify', return_value=target),
              patch.object(Path, 'samefile', autospec=True,
                           side_effect=lambda a, b: a == Path('/proc/10/exe') and b == binary) as same):
            self.windows = [flat, snap]
            self.assertEqual('shared', self.sync())
            self.assertFalse(path.exists())
            for other in (dict(flat, pid=9), dict(flat, group='Other'), dict(flat, instance='../plex-bin')):
                self.windows = [other]
                self.assertEqual('waiting', self.sync())
            self.windows = [flat]
            same.side_effect = lambda a, b: False
            self.assertEqual('waiting', self.sync())
            same.side_effect = lambda a, b: a == Path('/proc/10/exe') and b == binary
            self.assertEqual('multiple', self.sync(neighbours={'plex-bin'}))
            self.assertEqual('ready', self.sync(neighbours={'plex', 'plex-desktop'}))
            self.assertTrue(path.exists())
            self.windows.clear()
            self.assertEqual('ready', self.sync())
            binary.unlink()
            self.assertEqual('identity', self.sync())
            self.assertFalse(path.exists())

    def test_snap_pinned_icon_reports_the_path_before_ambiguous_labels(self):
        from dylathleen.commons.window_target import Target
        from dylathleen.commons.icon_choices import icon_key
        from dylathleen.gems.snap.model import SnapApplication
        self.model = SnapApplication(id='store', name='plex-desktop', installed=True, app=True, rev='88')
        self.key = icon_key(self.model)
        self.save()
        target = Target('snap', self.root, label='Plex')
        self.windows = [dict(self.window, instance='Plex', group='Plex')]
        pin = self.root / 'config/xfce4/panel/launcher-38/123.desktop'
        pin.parent.mkdir(parents=True)
        pin.write_text('[Desktop Entry]\nIcon=Plex\n')
        with (patch('dylathleen.commons.window_icons.identify', return_value=target),
              patch.object(Target, 'matches_binary', return_value=True)):
            self.assertEqual(Issue('consumer', pin), self.sync(neighbours={'plex'}))
            pin.unlink()
            self.assertEqual('multiple', self.sync(neighbours={'plex'}))
            self.assertFalse(theme().exists())

    def test_mismatch_own_icon_and_shared_name(self):
        choice = self.save()
        for change, expected in ((dict(pid=9), 'identity'), (dict(fallback=False), 'native'),
                                 (dict(instance='../Demo'), 'waiting'), (dict(instance='other'), 'waiting')):
            self.windows = [dict(self.window, **change)]
            self.assertEqual(expected, self.sync())
            self.assertFalse(theme().exists())
        self.windows = [self.window]
        self.assertEqual('multiple', self.sync(neighbours={'demo'}))
        self.assertEqual('ready', self.sync())
        self.windows.append(dict(self.window, pid=9, group='Other'))
        self.assertEqual('shared', self.sync())
        self.assertFalse(self.path.exists())
        self.assertEqual(choice, self.store.load(self.key)[0])

    def test_menu_actions_translations_and_pinned_launchers_block_name(self):
        self.save()
        for path in (self.root / 'lower/applications/a.desktop', self.root / 'config/xfce4/panel/launcher-1/a.desktop'):
            path.parent.mkdir(parents=True)
            for field in ('Icon=Demo', 'Icon[ru]=Demo', 'StartupWMClass=demo', '[Desktop Action A]\nIcon=Demo'):
                path.write_text('[Desktop Entry]\n' + field + '\n')
                expected = 'launcher' if 'StartupWMClass' in field else 'consumer'
                self.assertEqual(Issue(expected, path), self.sync())
            path.unlink()
        self.assertFalse(theme().exists())

    def test_unrelated_writable_launcher_is_scanned_but_never_copied(self):
        path = self.root / 'data/applications/other.desktop'
        path.parent.mkdir(parents=True)
        path.write_text('[Desktop Entry]\nIcon=Other\n')
        path.chmod(0o666)
        self.save()
        self.assertEqual('ready', self.sync())
        path.write_text('[Desktop Entry]\nIcon=Demo\n')
        self.assertEqual(Issue('consumer', path), self.sync())
        self.assertFalse(self.path.exists())
        self.assertEqual('[Desktop Entry]\nIcon=Demo\n', path.read_text())

    def test_pinned_flatpak_copy_must_match_export_and_keep_independent_icon(self):
        from dylathleen.commons.window_icons import _consumers, Limited
        from dylathleen.commons.window_target import Target

        source = self.root / 'lower/applications/org.test.Demo.desktop'
        source.parent.mkdir(parents=True)
        pinned = self.root / 'config/xfce4/panel/launcher-8/pinned.desktop'
        pinned.parent.mkdir(parents=True)
        common = ('[Desktop Entry]\nName=Demo\nType=Application\nX-Flatpak=org.test.Demo\n'
                  'StartupWMClass=demo\nIcon=org.test.Demo\n'
                  'Exec=/usr/bin/flatpak run --branch=stable --arch=x86_64 --command=demo ')
        source.write_text(common + '--file-forwarding org.test.Demo @@u %U @@\n')
        copy = common + f'org.test.Demo\nX-XFCE-Source={source.as_uri()}\n'
        pinned.write_text(copy)
        target = Target('flatpak', self.root, source, 'demo')
        choice = self.save()
        _consumers('demo', target, choice)
        for data in (copy.replace('stable', 'beta'), copy.replace('file:', 'other:'),
                     copy.replace('Icon=org.test.Demo', 'Icon=demo'), copy + '[Desktop Action A]\nIcon=demo\n'):
            pinned.write_text(data)
            with self.assertRaises(Limited):
                _consumers('demo', target, choice)

    def test_broken_link_and_higher_priority_theme_are_preserved(self):
        self.save()
        link = theme().parent / 'Demo.png'
        link.parent.mkdir(parents=True)
        link.symlink_to(self.root / 'missing')
        self.assertEqual(Issue('userfile', link), self.sync())
        self.assertTrue(link.is_symlink())
        link.unlink()
        self.probe.side_effect = lambda name='': dict(windows=self.windows, paths={'16': '/theme/Demo.svg'})
        self.assertEqual(Issue('theme', Path('/theme/Demo.svg')), self.sync())
        self.assertFalse(self.path.exists())

    def test_obsolete_inventory_cannot_publish(self):
        from threading import Event

        self.save()
        cancelled = Event()
        cancelled.set()
        self.assertIsNone(self.sync(cancelled=cancelled))
        self.assertFalse(theme().exists())

    def test_failed_gtk_verification_rolls_back_both_sizes(self):
        self.save()
        self.probe.side_effect = lambda name='': dict(windows=self.windows, paths={})
        self.assertEqual('theme', self.sync())
        self.assertFalse(self.path.exists())
        self.assertFalse((folder('16') / 'Demo.png').exists())

    def test_old_job_cannot_publish_after_newer_choice_or_reset(self):
        def replace(name=''):
            if name:
                self.save(Qt.blue)
            return self.inspect(name)

        self.save()
        self.probe.side_effect = replace
        self.assertIsNone(self.sync())
        self.assertFalse(self.path.exists())
        self.probe.side_effect = self.inspect
        self.assertEqual('ready', self.sync())
        self.assertEqual(Qt.blue, QImage(str(self.path)).pixelColor(0, 0))

        def reset(name=''):
            if name:
                self.store.reset(self.key)
            return self.inspect(name)

        self.probe.side_effect = reset
        self.assertIsNone(self.sync())
        self.probe.side_effect = self.inspect
        self.assertIsNone(self.sync())
        self.assertFalse(self.path.exists())

    def test_reset_after_foreign_edit_retains_changed_file_only(self):
        self.save()
        self.assertEqual('ready', self.sync())
        self.path.write_bytes(b'changed')
        self.store.reset(self.key)
        self.assertEqual('conflict', self.sync())
        self.assertEqual(b'changed', self.path.read_bytes())
        self.assertFalse((folder('16') / 'Demo.png').exists())

    def test_missing_session_and_damaged_private_copy(self):
        from dylathleen.commons.window_icons import Limited

        choice = self.save()
        self.probe.side_effect = Limited('session')
        self.assertEqual('session', self.sync())
        (self.store.directory / choice.filename).write_bytes(b'damaged')
        self.assertEqual('conflict', self.sync())
        self.assertFalse(theme().exists())


class WindowTargetTest(TestCase):
    def test_xres_peer_must_run_the_registered_file(self):
        from dylathleen.commons.window_target import Target

        self.assertTrue(Target('bin', Path('/proc/self/exe').resolve()).owns(os.getpid()))
        self.assertFalse(Target('bin', Path('/bin/true')).owns(os.getpid()))
        self.assertFalse(Target('bin', Path('/bin/true')).owns(0))

    def test_flatpak_scope_branch_origin_and_live_mount(self):
        from dylathleen.commons.window_target import _flatpak
        from dylathleen.gems.flatpak.model import FlatpakApplication

        app = FlatpakApplication(id='org.demo.Player', installation='system', installed=True,
                                 arch='x86_64', branch='stable', origin='flathub')
        row = 'org.demo.Player\tx86_64\tstable\tflathub\tsystem\tabcdef\n'
        with TemporaryDirectory() as temp, patch.dict(os.environ, FLATPAK_SYSTEM_DIR=temp):
            branch = Path(temp) / 'app/org.demo.Player/x86_64/stable'
            active = branch / 'abcdef123456'
            active.mkdir(parents=True)
            (branch / 'active').symlink_to(active)
            with patch('subprocess.check_output', return_value=row) as refs:
                self.assertEqual(active / 'files', _flatpak(app))
                for other in (row + row.replace('system', 'user'), row + row.replace('stable', 'beta'),
                              row.replace('flathub', 'other'), row.replace('abcdef', '123456')):
                    refs.return_value = other
                    with self.assertRaises(MenuError):
                        _flatpak(app)

    def test_wayland_does_not_start_probe(self):
        from dylathleen.commons.window_icons import Limited, probe

        with patch.dict(os.environ, XDG_SESSION_TYPE='wayland'), patch('subprocess.check_output') as called:
            with self.assertRaisesRegex(Limited, 'session'):
                probe()
            called.assert_not_called()


class WindowProbeTest(TestCase):
    def test_only_local_implicit_screen_zero_is_equivalent(self):
        from dylathleen.commons.window_probe import check_profile, ProbeError

        for display in (b':0', b':12', b':101'):
            check_profile({b'DISPLAY': display}, {b'DISPLAY': display + b'.0'})
            check_profile({b'DISPLAY': display + b'.0'}, {b'DISPLAY': display})
        check_profile({b'DISPLAY': b':1.2'}, {b'DISPLAY': b':1.2'})
        for value in (b':1', b':0.1', b':0.00', b':0.0.0', b'host:0', b'unix:0', b'', None):
            with self.subTest(value=value), self.assertRaisesRegex(ProbeError, 'display'):
                check_profile({b'DISPLAY': value}, {b'DISPLAY': b':0'})
        with self.assertRaises(ProbeError):
            check_profile({}, {})

    def test_all_other_profile_fields_still_match_exactly(self):
        from dylathleen.commons.window_probe import check_profile, ProbeError

        for key in (b'HOME', b'XDG_CONFIG_HOME', b'XDG_DATA_HOME', b'XDG_DATA_DIRS'):
            with self.subTest(key=key), self.assertRaisesRegex(ProbeError, 'profile'):
                check_profile({b'DISPLAY': b':0', key: b'/one'}, {b'DISPLAY': b':0.0', key: b'/two'})

    def test_isolated_probe_failure_carries_a_known_reason_only(self):
        from dylathleen.commons.window_icons import Limited, probe

        with patch.dict(os.environ, XDG_SESSION_TYPE='x11', XDG_CURRENT_DESKTOP='XFCE', DISPLAY=':0',
                        DBUS_SESSION_BUS_ADDRESS='fake'):
            for code in ('display', 'profile', 'panel', 'tasklist', 'xres', 'libraries', 'unknown'):
                output = ('{"error":"' + code + '"}').encode()
                error = subprocess.CalledProcessError(1, [], output=output)
                expected = code if code != 'unknown' else 'session'
                with patch('subprocess.check_output', side_effect=error), self.assertRaisesRegex(Limited, expected):
                    probe()


class FlatpakWindowTest(TestCase):
    row = 'org.demo.Player\tx86_64\tstable\tflathub\tsystem\tabcdef\n'
    common = ('[Desktop Entry]\nName=Player\nType=Application\nStartupWMClass=demo\n'
              'Icon=org.demo.Player\n')

    def setUp(self):
        from dylathleen.commons import window_icons
        from dylathleen.commons.icon_choices import icon_key
        from dylathleen.gems.flatpak.model import FlatpakApplication

        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        repo = self.root / 'flatpak'
        exports = repo / 'exports/share'
        lower = self.root / 'system'
        config = self.root / 'config'
        env = patch.dict(os.environ, HOME=temp.name, FLATPAK_SYSTEM_DIR=str(repo), XDG_CONFIG_HOME=str(config),
                         XDG_DATA_HOME=str(self.root / 'data'), XDG_DATA_DIRS=f'{exports}:{lower}')
        env.start()
        self.addCleanup(env.stop)
        self.store = IconChoices()
        model = FlatpakApplication(id='org.demo.Player', name='Player', installation='system', installed=True,
                                   arch='x86_64', branch='stable', origin='flathub')
        self.key = icon_key(model)
        active = repo / 'app/org.demo.Player/x86_64/stable/abcdef123456'
        entry = 'applications/org.demo.Player.desktop'
        source = exports / entry
        inner = active / 'files/share' / entry
        exported = active / 'export/share' / entry
        self.link = lower / entry
        self.pin = config / 'xfce4/panel/launcher-19/123.desktop'
        for path in (source, inner, exported, self.pin, self.link):
            path.parent.mkdir(parents=True)
        (active.parent / 'active').symlink_to(active)
        self.metadata = active / 'metadata'
        self.metadata.write_text('[Application]\nname=org.demo.Player\ncommand=startdemo\n')
        exported.write_text(self.common + 'X-Flatpak=org.demo.Player\nExec=/usr/bin/flatpak run --branch=stable '
                            '--arch=x86_64 --command=startdemo --file-forwarding org.demo.Player @@u %U @@\n')
        source.symlink_to(exported)
        inner.write_text(self.common + 'Exec=startdemo %U\n')
        self.link.symlink_to(inner)
        self.pinned = self.common + f'Exec=flatpak run org.demo.Player\nX-XFCE-Source={source.as_uri()}\n'
        self.pin.write_text(self.pinned)
        self.store.save(self.key, image(), 'theme', 'folder')
        self.windows = [dict(instance='demo', group='Demo', pid=10, normal=True, fallback=True)]
        self.panel_flatpak = True
        self.sync = lambda: window_icons.sync(self.store, model)
        self.paths = [folder(size) / 'demo.png' for size in ('16', '32')]
        for item in (patch('dylathleen.commons.window_target.Target.owns', lambda target, pid: pid == 10),
                     patch.object(window_icons, 'probe', side_effect=self.inspect)):
            item.start()
            self.addCleanup(item.stop)
        refs = patch('subprocess.check_output', return_value=self.row)
        self.refs = refs.start()
        self.addCleanup(refs.stop)

    def inspect(self, name=''):
        paths = {size: str(path) for size, path in zip(('16', '32'), self.paths) if path.is_file()}
        return dict(windows=self.windows, paths=paths, panel_flatpak=self.panel_flatpak)

    def test_active_inner_link_and_verified_short_panel_command(self):
        for suffix in ('', 'X-Flatpak=org.demo.Player\n'):
            self.pin.write_text(self.pinned + suffix)
            self.assertEqual('ready', self.sync())
        self.panel_flatpak = False
        self.assertEqual(Issue('launcher', self.pin), self.sync())
        self.assertFalse(any(path.exists() for path in self.paths))
        self.pin.write_text(self.pinned.replace('Exec=flatpak', 'Exec=/usr/bin/flatpak'))
        self.assertEqual('ready', self.sync())
        self.refs.return_value += self.row.replace('system', 'user')
        self.assertEqual('multiple', self.sync())
        self.assertFalse(any(path.exists() for path in self.paths))

    def test_unverified_pin_and_icon_consumers_still_block(self):
        for data in (self.pinned.replace('file:', 'other:'), self.pinned.replace('run ', 'run --branch=beta '),
                     self.pinned.replace('run ', 'run --command=other '), self.pinned.replace('run ', 'run %U '),
                     self.pinned.replace('run org.demo.Player', 'run org.demo.Other'),
                     self.pinned + 'X-Flatpak=org.demo.Other\n',
                     self.pinned + '[Desktop Action A]\nStartupWMClass=demo\n'):
            self.pin.write_text(data)
            self.assertEqual(Issue('launcher', self.pin), self.sync())
            self.assertEqual(data, self.pin.read_text())
        for data in ('Icon[ru]=demo', '[Desktop Action A]\nIcon=demo.png'):
            self.pin.write_text(self.pinned + data + '\n')
            self.assertEqual(Issue('consumer', self.pin), self.sync())
        self.assertFalse(theme().exists())

    def test_foreign_window_command_or_duplicate_file_is_not_proof(self):
        self.windows[0]['pid'] = 11
        self.assertEqual('identity', self.sync())
        self.windows[0]['pid'] = 10
        metadata = self.metadata.read_text()
        self.metadata.write_text(metadata.replace('startdemo', 'another'))
        self.assertEqual(Issue('launcher', self.link), self.sync())
        self.metadata.write_text(metadata)
        copy = self.root / 'copy'
        copy.write_bytes(self.link.read_bytes())
        self.link.unlink()
        self.link.symlink_to(copy)
        self.assertEqual(Issue('launcher', self.link), self.sync())
        copy.unlink()
        self.assertEqual(Issue('scan', self.link), self.sync())
        self.assertTrue(self.link.is_symlink())
        self.assertFalse(theme().exists())

    def fallback(self, path):
        from dylathleen.commons import window_icons

        path.parent.mkdir(parents=True, exist_ok=True)
        self.assertTrue(image(Qt.yellow).save(str(path), 'PNG'))

        def lookup(name=''):
            result = self.inspect(name)
            for size in ('16', '32'):
                result['paths'].setdefault(size, str(path))
            return result

        probe = patch.object(window_icons, 'probe', side_effect=lookup)
        result = probe.start()
        self.addCleanup(probe.stop)
        return result

    def test_both_launchers_user_png_replacement_and_reset(self):
        for path in (self.root / '.icons/demo.png', theme().parent / 'demo.png'):
            self.fallback(path)
            self.store.save(self.key, image(Qt.red), 'theme', 'folder')
            files = (path, self.link, self.pin)

            def snapshot():
                return [(p.lstat().st_ino, p.lstat().st_ctime_ns, p.read_bytes()) for p in files]

            before = snapshot()
            self.assertEqual('ready', self.sync())
            self.assertEqual(before, snapshot())
            self.store.save(self.key, image(Qt.green), 'file', 'other.png')
            self.assertEqual('ready', self.sync())
            self.assertTrue(all(QImage(str(p)).pixelColor(0, 0) == Qt.green for p in self.paths))
            self.assertEqual(before, snapshot())
            self.store.reset(self.key)
            self.assertIsNone(self.sync())
            self.assertFalse(any(p.exists() for p in self.paths))
            self.assertEqual(before, snapshot())
            path.unlink()

    def test_user_change_during_publication_rolls_back_only_managed_files(self):
        path = self.root / '.icons/demo.png'
        probe = self.fallback(path)
        lookup = probe.side_effect

        def replace(name=''):
            if all(p.exists() for p in self.paths):
                image(Qt.blue).save(str(path), 'PNG')
            return lookup(name)

        probe.side_effect = replace
        self.assertEqual(Issue('changed', path), self.sync())
        self.assertEqual(Qt.blue, QImage(str(path)).pixelColor(0, 0))
        self.assertFalse(any(p.exists() for p in self.paths))

    def test_user_edit_while_active_survives_reset(self):
        path = self.root / '.icons/demo.png'
        self.fallback(path)
        self.assertEqual('ready', self.sync())
        path.write_bytes(b'changed')
        self.store.reset(self.key)
        self.assertIsNone(self.sync())
        self.assertEqual(b'changed', path.read_bytes())
        self.assertFalse(any(p.exists() for p in self.paths))

    def test_symlink_hardlink_invalid_and_competing_fallbacks(self):
        path = self.root / '.icons/demo.png'
        self.fallback(path)
        extra = theme().parent / path.name
        extra.parent.mkdir(parents=True)
        extra.write_bytes(path.read_bytes())
        self.assertEqual(Issue('userfile', extra), self.sync())
        extra.rename(self.root / 'other')
        path.unlink()
        path.symlink_to(self.root / 'other')
        self.assertEqual(Issue('userfile', path), self.sync())
        self.assertTrue(path.is_symlink())
        path.unlink()
        os.link(self.root / 'other', path)
        self.assertEqual(Issue('userfile', path), self.sync())
        path.unlink()
        path.write_bytes(b'invalid')
        self.assertEqual(Issue('userfile', path), self.sync())
        self.assertEqual(b'invalid', path.read_bytes())
        self.assertFalse(any(p.exists() for p in self.paths))

    def test_inconsistent_gtk_lookup_or_occupied_destination(self):
        path = self.root / '.icons/demo.png'
        probe = self.fallback(path)
        lookup = probe.side_effect
        other = self.root / 'theme/demo.png'

        def shadow(name=''):
            state = lookup(name)
            state['paths']['32'] = str(other)
            return state

        probe.side_effect = shadow
        self.assertEqual(Issue('theme', other), self.sync())
        probe.side_effect = lookup
        occupied = self.paths[0]
        occupied.parent.mkdir(parents=True)
        occupied.write_bytes(b'foreign')
        self.assertEqual(Issue('theme', occupied), self.sync())
        self.assertEqual(b'foreign', occupied.read_bytes())
        self.assertFalse(self.paths[1].exists())
