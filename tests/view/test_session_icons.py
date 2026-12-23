import os
import struct
from dataclasses import asdict, replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from PyQt5.QtGui import QImage

from dylathleen.commons.icon_choices import IconChoices
from dylathleen.session.feedback import Blocked, _results, receipt
from dylathleen.session.journal import Journal, Record, fingerprint
from dylathleen.session.pixels import render, selected, validate
from dylathleen.session.x11 import MAX_ICON, Unavailable, X11

BLUE = struct.pack('=III', 1, 1, 0xff0000ff)
RED = struct.pack('=III', 1, 1, 0xffff0000)
GREEN = struct.pack('=III', 1, 1, 0xff00ff00)


class IconTest(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.scope = SimpleNamespace(directory=Path(tmp.name), key='session')
        env = patch.dict(os.environ, HOME=tmp.name, XDG_DATA_HOME=tmp.name + '/data')
        env.start()
        self.addCleanup(env.stop)

    def test_exact_cardinal_sequence_and_limits(self):
        for data in (None, BLUE, BLUE + RED, BLUE * 64):
            validate(data)
        for data in (b'', BLUE[:-1], BLUE + b'x', BLUE * 65, bytes(8),
                     struct.pack('=II', 0xffffffff, 2), bytes(MAX_ICON + 4)):
            with self.assertRaises(Unavailable):
                validate(data)

    def test_render_uses_unpremultiplied_argb_and_preserves_aspect(self):
        image = QImage(8, 4, QImage.Format_ARGB32)
        image.fill(0x80ff0000)
        data = render(image)
        validate(data)
        self.assertEqual((16, 16, 0), struct.unpack_from('=III', data))
        self.assertEqual((0x80ff0000,), struct.unpack_from('=I', data, 8 + 4 * 16 * 8))
        self.assertLess(len(data), 256 * 1024)

    def test_selected_checks_index_and_content_without_recovering_menu(self):
        image = QImage(32, 32, QImage.Format_ARGB32)
        image.fill(0xff00ff00)
        store = IconChoices()
        choice = store.save('key', image, 'test', 'green')
        with patch.object(store, '_index', side_effect=AssertionError):
            self.assertEqual(render(image), selected(store, 'key', choice.digest))
            with self.assertRaises(Unavailable):
                selected(store, 'key', 'b' * 64)
            (store.directory / choice.filename).write_bytes(b'changed')
            with self.assertRaises(Unavailable):
                selected(store, 'key', choice.digest)

    def test_journal_permissions_budget_corruption_and_server_replacement(self):
        journal = Journal(self.scope, [1, 2, 3])
        record = Record(7, 42, 63, 1, 2, 'a' * 64, 'b' * 32, BLUE, 'c' * 64, fingerprint(RED))
        journal.save(record)
        path = journal.path / '7'
        self.assertEqual(0o600, path.stat().st_mode & 0o777)
        self.assertEqual(0o700, journal.path.stat().st_mode & 0o777)
        with patch('dylathleen.session.journal.BUDGET', len(BLUE)):
            with self.assertRaises(Unavailable):
                journal.save(replace(record, xid=8))
        self.assertEqual(record, Journal(self.scope, [1, 2, 3]).rows[7])
        path.write_bytes(path.read_bytes()[:-1])
        self.assertIn(7, Journal(self.scope, [1, 2, 3]).invalid)
        journal.save(record)
        self.assertFalse(Journal(self.scope, [1, 4, 3]).rows)
        self.assertFalse(path.exists())

    def test_exchange_stops_on_a_last_moment_change_and_always_ungrabs(self):
        x = X11.__new__(X11)
        x.lib, x.conn = Mock(), None
        x.fits, x.pid, x.marker = Mock(return_value=True), Mock(return_value=4), Mock(return_value=b'mark')
        x.icon, x._replace = Mock(return_value=GREEN), Mock()
        with self.assertRaises(Unavailable):
            x.exchange(1, 4, b'mark', BLUE, b'mark', RED)
        x._replace.assert_not_called()
        x.lib.xcb_ungrab_server.assert_called_once()
        x.lib.xcb_flush.assert_called_once()


class FakeWindows:
    def __init__(self):
        self.icons = {7: BLUE, 8: None}
        self.markers = {}
        self.pid = lambda xid: 42
        self.server = lambda: [11, 12, 13]
        self.icon = self.icons.get
        self.marker = self.markers.get
        self.fits = lambda data: True
        self.writes = 0

    def exchange(self, xid, pid, marker, current, generation, replacement):
        if self.marker(xid) != marker or self.icon(xid) != current or self.pid(xid) != pid:
            raise Unavailable()
        self.markers[xid] = generation
        self.icons[xid] = replacement
        self.writes += 1


class RecoveryTest(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.scope = SimpleNamespace(directory=Path(tmp.name), key='session')
        env = patch.dict(os.environ, HOME=tmp.name, XDG_DATA_HOME=tmp.name + '/data')
        env.start()
        self.addCleanup(env.stop)
        self.store = IconChoices()
        self.x = FakeWindows()
        check = patch('dylathleen.session.overrides.process', return_value=(1, 2))
        self.process = check.start()
        self.addCleanup(check.stop)
        self.restart()

    def restart(self):
        from dylathleen.session.overrides import Overrides
        self.owner = Overrides(self.x, self.scope, self.store)

    def choose(self, xid, color, confirm=lambda *_: True):
        image = QImage(32, 32, QImage.Format_ARGB32)
        image.fill(color)
        key = str(xid)
        choice = self.store.save(key, image, 'test', 'color')
        self.owner.update(xid, dict(pid=42, start=63, key=key, digest=choice.digest), confirm)
        return render(image)

    def test_independent_icons_exact_rollback_and_absence(self):
        self.choose(7, 0xffff0000)
        green = self.choose(8, 0xff00ff00)
        red = self.choose(7, 0xffff9900)
        self.assertEqual({7: red, 8: green}, self.x.icons)
        self.restart()
        self.owner.retain({'8': 'keep'})
        self.assertEqual({7: BLUE, 8: green}, self.x.icons)
        self.assertEqual('restored', receipt(self.scope, '7', 0))
        self.owner.retain({})
        self.assertEqual({7: BLUE, 8: None}, self.x.icons)
        self.assertEqual('deferred', receipt(self.scope, '8', 0))
        self.assertIsNone(receipt(self.scope, '8', float('inf')))
        self.assertFalse(any(self.owner.journal.path.iterdir()))

    def test_client_wins_across_events_restart_and_reset(self):
        self.choose(7, 0xffff0000)
        self.x.icons[7] = GREEN
        for _ in range(3):
            self.choose(7, 0xffff0000)
            self.assertEqual('dynamic', self.owner.status[7])
            self.restart()
        self.assertEqual(1, self.x.writes)
        self.owner.retain({})
        self.assertEqual(GREEN, self.x.icon(7))
        self.choose(7, 0xffff0000)
        self.x.icons[7] = BLUE
        self.choose(7, 0xff123456)
        self.owner.retain({})
        self.assertEqual(BLUE, self.x.icon(7))

    def test_no_replay_on_other_executable_pid_or_generation(self):
        self.choose(7, 0xffff0000)
        self.restart()
        self.process.return_value = (1, 3)
        self.owner.retain({})
        self.process.return_value = (1, 2)
        self.x.pid = lambda xid: 43
        self.owner.retain({})
        self.x.pid = lambda xid: 42
        self.x.markers[7] = b'other'
        self.owner.retain({})
        self.assertEqual(1, self.x.writes)
        self.assertEqual('blocked', receipt(self.scope, '7', 0))

    def test_unavailable_or_stale_proof_never_authorizes_a_write(self):
        self.choose(7, 0xffff0000, lambda *_: False)
        self.assertEqual('blocked', self.owner.status[7])
        self.assertEqual(Blocked('verification'), self.owner.failures[7])
        self.assertEqual(0, self.x.writes)
        self.x.icons[8] = b'bad'
        self.choose(8, 0xff00ff00)
        self.assertEqual('blocked', self.owner.status[8])
        self.assertEqual(Blocked('property'), self.owner.failures[8])
        self.assertEqual(0, self.x.writes)

    def test_permissions_direct_and_personal_choices_without_a_private_ancestor(self):
        for parent, share, failure in ((0o775, 0o775, 'writable'), (0o775, 0o755, 'private'),
                                       (0o775, 0o700, None), (0o755, 0o775, 'writable'), (0o755, 0o755, None)):
            with self.subTest(parent=oct(parent), share=oct(share)), TemporaryDirectory(dir='/tmp') as tmp:
                home = Path(tmp)
                data = home / '.local/share'
                data.mkdir(parents=True)
                home.chmod(0o750)
                data.parent.chmod(parent)
                data.chmod(share)
                with patch.dict(os.environ, HOME=tmp, XDG_DATA_HOME=str(data)):
                    self.store = IconChoices()
                    self.x = FakeWindows()
                    self.restart()
                    for color in (0xffff0000, 0xff00ff00):
                        image = self.choose(7, color)
                        _, saved = self.store.load('7')
                        self.assertEqual(image, render(saved))
                        if failure:
                            self.assertEqual('blocked', self.owner.status[7])
                            error = self.owner.failures[7]
                            self.assertEqual((failure, str(data)), (error.code, error.path))
                            self.assertIn(f'{share:04o}', error.details)
                            if failure == 'private':
                                self.assertIn(str(data.parent), error.details)
                                self.assertIn('0775', error.details)
                            self.assertEqual(0, self.x.writes)
                            self.assertFalse(self.owner.journal.rows or self.x.markers)
                        else:
                            self.assertEqual('direct', self.owner.status[7])
                            self.assertFalse(self.owner.failures)
                            self.assertEqual(image, self.x.icon(7))
                        self.assertEqual((0o750, parent, share),
                                         tuple(p.stat().st_mode & 0o777 for p in (home, data.parent, data)))
                    self.owner.retain({})
                    self.assertEqual(BLUE, self.x.icon(7))
                    self.assertIsNone(self.x.marker(7))

    def test_rejected_link_reports_its_own_mode_without_following_it(self):
        from dylathleen.session.feedback import storage_issue
        with TemporaryDirectory() as tmp, patch.dict(os.environ, HOME=tmp, XDG_DATA_HOME=tmp + '/.local/share'):
            target = Path(tmp) / 'elsewhere'
            target.mkdir(mode=0o700)
            link = Path(tmp) / '.local'
            link.symlink_to(target)
            store = IconChoices()
            self.store = store
            self.restart()
            self.choose(7, 0xffff0000)
            error = self.owner.failures[7]
            self.assertEqual(('directory', str(link)), (error.code, error.path))
            self.assertIn(f'{link.lstat().st_mode & 0o777:04o}', error.details)
            self.assertEqual(error, storage_issue(store))
            self.assertEqual(0, self.x.writes)

    def test_direct_failure_classification_and_recovery(self):
        for source, name, failure, code in ((self.x, 'icon', Unavailable(), 'x11'),
                                            (self.owner.journal, 'save', OSError(), 'journal')):
            with patch.object(source, name, side_effect=failure):
                self.choose(7, 0xffff0000)
                self.assertEqual(Blocked(code), self.owner.failures[7])
        with patch('dylathleen.session.overrides.selected', side_effect=ValueError()):
            self.choose(7, 0xffff0000)
            self.assertEqual(Blocked('stored'), self.owner.failures[7])
        self.assertEqual(0, self.x.writes)
        self.choose(7, 0xff00ff00)
        self.assertEqual('direct', self.owner.status[7])
        self.assertNotIn(7, self.owner.failures)

    def test_diagnostics_are_bound_to_selection_and_never_grant_fallback(self):
        row = dict(reason='eligible', key='app', digest='current', icon='blocked')
        error = Blocked('owner', '/tmp/<test>', 'UID 1, GID 2, 0755')
        rows = {1: dict(row, icon='direct'), 2: dict(row, icon='dynamic'),
                3: dict(row, icon_error={'code': 'direct'}), 4: dict(row, icon_error=asdict(error))}

        def result():
            return _results({'windows': rows}, {'app': 'current'})['app']

        self.assertEqual(error, result())
        rows[4]['digest'] = 'old'
        self.assertEqual(Blocked('blocked'), result())
        rows[3]['reason'] = 'unmatched'
        self.assertEqual('dynamic', result())

    def test_choice_after_interrupted_reset_gets_a_new_generation(self):
        for step in ('prepared', 'restored', 'untagged'):
            with self.subTest(step=step):
                self.choose(7, 0xffff0000)
                marker = self.x.marker(7)
                row = self.owner.journal.rows[7]
                self.owner.journal.save(replace(row, restoring=True))
                if step != 'prepared':
                    self.x.icons[7] = BLUE
                if step == 'untagged':
                    self.x.markers.pop(7)
                self.restart()
                green = self.choose(7, 0xff00ff00)
                self.assertEqual('direct', self.owner.status[7])
                self.assertNotEqual(marker, self.x.marker(7))
                self.assertEqual(green, self.x.icon(7))
                self.owner.retain({})
                self.assertEqual(BLUE, self.x.icon(7))
                self.assertFalse(self.owner.journal.rows)

    def test_crash_either_side_of_marker_icon_commit_and_cleanup(self):
        class Crash(BaseException):
            pass

        for step in ('prepare', 'marker', 'icon', 'commit', 'restore'):
            with self.subTest(step=step):
                self.x = FakeWindows()
                self.restart()
                self.choose(7, 0xffff0000)
                original = self.x.exchange

                def interrupted(xid, pid, marker, current, generation, replacement):
                    if step == 'marker':
                        self.x.markers[xid] = generation
                    elif step == 'icon':
                        original(xid, pid, marker, current, generation, replacement)
                    raise Crash()

                if step == 'marker':
                    self.owner.retain({})
                if step in ('prepare', 'marker', 'icon'):
                    with patch.object(self.x, 'exchange', interrupted), self.assertRaises(Crash):
                        self.choose(7, 0xff00ff00)
                else:
                    self.choose(7, 0xff00ff00)
                    if step == 'restore':
                        with patch.object(self.owner.journal, 'forget', side_effect=Crash), self.assertRaises(Crash):
                            self.owner.retain({})
                self.restart()
                self.owner.retain({})
                self.assertEqual(BLUE, self.x.icon(7))
                self.assertIsNone(self.x.marker(7))
                self.assertFalse(self.owner.journal.rows)
