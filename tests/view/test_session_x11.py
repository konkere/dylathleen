import ctypes as c
import struct
from unittest import TestCase
from unittest.mock import Mock, patch

from dylathleen.session.x11 import Unavailable, X11


class WireTest(TestCase):
    def setUp(self):
        self.x = X11.__new__(X11)
        self.x.lib = Mock()
        self.x.conn = None
        self.x.xres = True
        self.x.atoms = {'WM_CLASS': 65, 'STRING': 31, 'WINDOW': 33}

    def test_only_one_local_pid_and_no_fallback(self):
        packet = struct.pack('=8I', 1, 4, 1, 0, 0, 0, 0, 0) + struct.pack('=4I', 0x400000, 2, 4, 872)
        with patch.object(self.x, 'resource', return_value=packet) as query:
            self.assertEqual(872, self.x.pid(0x400031))
            query.assert_called_once_with(4, struct.pack('=III', 1, 0x400031, 2), 4)
            for offset, value in ((8, 2), (36, 1), (40, 0), (44, 0), (44, 0xffffffff)):
                query.return_value = packet[:offset] + struct.pack('=I', value) + packet[offset + 4:]
                with self.assertRaises(Unavailable):
                    self.x.pid(0x400031)
            query.reset_mock()
            self.x.xres = False
            with self.assertRaises(Unavailable):
                self.x.pid(0x400031)
            query.assert_not_called()

    def test_property_is_never_truncated_or_reinterpreted(self):
        def read(fmt=8, kind=31, remaining=0, size=6):
            header = struct.pack('=BBHIIII12x', 1, fmt, 0, 2, kind, remaining, size)
            with patch.object(self.x, 'reply', return_value=header + b'ab\0cd\0\0\0'):
                return self.x.prop(22, 'WM_CLASS', 'STRING')

        self.assertEqual(b'ab\0cd\0', read())
        self.assertIsNone(read(kind=0))
        for args in [dict(fmt=32), dict(kind=33), dict(remaining=1), dict(size=22)]:
            with self.assertRaises(Unavailable):
                read(**args)

    def test_bad_window_and_oversized_reply(self):
        lib = self.x.lib
        lib.xcb_wait_for_reply.return_value = None
        with self.assertRaises(Unavailable):
            self.x.reply(1)
        lib.free.assert_not_called()
        data = c.create_string_buffer(struct.pack('=II', 1, 0xffffffff))
        lib.xcb_wait_for_reply.return_value = c.addressof(data)
        with self.assertRaises(Unavailable):
            self.x.reply(1, 4096)
        lib.free.assert_called_once()
