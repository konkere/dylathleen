import os
import struct
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from PyQt5.QtGui import QImage

from dylathleen.commons.icon_choices import IconChoices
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
