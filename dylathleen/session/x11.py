"""EWMH and X-Resource 1.2 client on the session's XCB connection."""
import ctypes as c
import socket
import struct
from pathlib import Path

from dylathleen.session.identity import start

ICON = '_NET_WM_ICON'
MARK = '_DYLATHLEEN_ICON_V1'
MAX_ICON = 2 * 1024 * 1024

ATOMS = ('WINDOW', 'ATOM', 'STRING', 'WM_CLASS', 'WM_TRANSIENT_FOR', 'WM_HINTS',
         '_NET_CLIENT_LIST', '_NET_SUPPORTING_WM_CHECK', '_NET_WM_WINDOW_TYPE',
         '_NET_WM_WINDOW_TYPE_NORMAL', '_NET_WM_WINDOW_TYPE_DOCK', '_NET_WM_STATE',
         '_NET_WM_STATE_SKIP_TASKBAR', ICON, '_NET_WM_PID', 'CARDINAL', MARK)
PROPERTY_CHANGE = 1 << 22
STRUCTURE_NOTIFY = 1 << 17
CW_EVENT_MASK = 1 << 11
PID_MASK = 2


class Unavailable(Exception):
    """Missing reply, BadWindow, malformed or oversized property."""


class InvalidProperty(Unavailable):
    """The property has an unexpected type, format or size."""


class Changed(Unavailable):
    """The X client or property no longer matches the checked snapshot."""


class Screens(c.Structure):
    _fields_ = [('data', c.POINTER(c.c_uint32)), ('remaining', c.c_int), ('index', c.c_int)]


class Extension(c.Structure):
    _fields_ = [('name', c.c_char_p), ('global_id', c.c_int)]


class Request(c.Structure):
    _fields_ = [('count', c.c_size_t), ('ext', c.POINTER(Extension)), ('opcode', c.c_uint8), ('void', c.c_uint8)]


class Vector(c.Structure):
    _fields_ = [('base', c.c_void_p), ('length', c.c_size_t)]


RESOURCE = Extension(b'X-Resource', 0)


class X11:
    def __init__(self, display):
        self.conn = display.connection
        lib = self.lib = display.lib
        lib.xcb_setup_roots_iterator.restype = Screens
        lib.xcb_request_check.restype = lib.xcb_wait_for_reply.restype = lib.xcb_get_extension_data.restype = c.c_void_p
        screens = lib.xcb_setup_roots_iterator(c.c_void_p(lib.xcb_get_setup(self.conn)))
        for _ in range(display.screen):
            lib.xcb_screen_next(c.byref(screens))
        self.root = screens.data[0]
        self.atoms = {}
        for name in ATOMS:
            seq = lib.xcb_intern_atom(self.conn, 0, len(name), name.encode())
            self.atoms[name] = struct.unpack_from('=I', self.reply(seq), 8)[0]
        info = lib.xcb_get_extension_data(self.conn, c.byref(RESOURCE))
        self.xres = False
        if info and c.c_uint8.from_address(info + 8).value:
            try:
                version = self.resource(0, struct.pack('=BBH', 1, 2, 0))
                self.xres = struct.unpack_from('=HH', version, 8) >= (1, 2)
            except Unavailable:
                pass

    def reply(self, seq, limit=0):
        # Checked requests return errors here, never through an Xlib fatal handler.
        ptr = self.lib.xcb_wait_for_reply(self.conn, seq, None)
        if not ptr:
            raise Unavailable()
        try:
            size = c.c_uint32.from_address(ptr + 4).value
            if size > limit:
                raise Unavailable()
            return c.string_at(ptr, 32 + 4 * size)
        finally:
            self.lib.free(c.c_void_p(ptr))

    def resource(self, opcode, body, limit=0):
        # XResproto.h: QueryVersion and QueryClientIds. xcb_send_request fills
        # the 4-byte header and reserves two preceding iovecs (xcbext.h).
        buffer = c.create_string_buffer(bytes(4) + body)
        parts = (Vector * 3)()
        parts[2] = Vector(c.addressof(buffer), 4 + len(body))
        request = Request(1, c.pointer(RESOURCE), opcode, 0)
        seq = self.lib.xcb_send_request(self.conn, 1, c.byref(parts, 2 * c.sizeof(Vector)), c.byref(request))
        return self.reply(seq, limit)

    def pid(self, xid):
        if not self.xres:
            raise Unavailable()
        reply = self.resource(4, struct.pack('=III', 1, xid, PID_MASK), 4)
        if len(reply) != 48 or struct.unpack_from('=I', reply, 8)[0] != 1:
            raise Unavailable()
        _, mask, size, pid = struct.unpack_from('=4I', reply, 32)
        if mask != PID_MASK or size != 4 or not 0 < pid < 2**31:
            raise Unavailable()
        return pid

    def checked(self, seq):
        error = self.lib.xcb_request_check(self.conn, seq)
        if error:
            self.lib.free(c.c_void_p(error))
            raise Unavailable()
        if self.lib.xcb_connection_has_error(self.conn):
            raise Unavailable()

    def subscribe(self, xid, enable=True):
        mask = PROPERTY_CHANGE | (STRUCTURE_NOTIFY if xid != self.root else 0)
        value = c.c_uint32(mask if enable else 0)
        self.checked(self.lib.xcb_change_window_attributes_checked(self.conn, xid, CW_EVENT_MASK, c.byref(value)))

    def overridden(self, xid):
        reply = self.reply(self.lib.xcb_get_window_attributes(self.conn, xid), 3)
        return bool(reply[27])

    def prop(self, xid, name, kind, limit=64, *, raw=False):
        seq = self.lib.xcb_get_property(self.conn, 0, xid, self.atoms[name], 0, 0, limit)
        reply = self.reply(seq, limit)
        actual, remaining, count = struct.unpack_from('=III', reply, 8)
        if not actual:
            return None
        fmt = 8 if kind == 'STRING' else 32
        if (actual != self.atoms[kind] or remaining or reply[1] != fmt
                or len(reply) != 32 + 4 * ((count * fmt + 31) // 32)):
            raise InvalidProperty()
        if fmt == 8 or raw:
            return reply[32:32 + count * (fmt // 8)]
        return struct.unpack_from(f'={count}I', reply, 32)

    def server(self):
        fd = self.lib.xcb_get_file_descriptor(self.conn)
        with socket.fromfd(fd, socket.AF_UNIX, socket.SOCK_STREAM) as peer:
            pid, _, _ = struct.unpack('=iII', peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        if pid <= 0:
            raise Unavailable()
        return [pid, start(Path('/proc') / str(pid)), self.root]

    def icon(self, xid):
        return self.prop(xid, ICON, 'CARDINAL', MAX_ICON // 4, raw=True)

    def marker(self, xid):
        return self.prop(xid, MARK, 'STRING', 8)

    def fits(self, data):
        return data is None or len(data) <= min(MAX_ICON, 4 * (self.lib.xcb_get_maximum_request_length(self.conn) - 7))

    def _replace(self, xid, name, data):
        atom = self.atoms[name]
        if data is None:
            self.checked(self.lib.xcb_delete_property_checked(self.conn, xid, atom))
        else:
            kind, width = ('CARDINAL', 4) if name == ICON else ('STRING', 1)
            self.checked(self.lib.xcb_change_property_checked(self.conn, 0, xid, atom, self.atoms[kind],
                                                              width * 8, len(data) // width, data))

    def exchange(self, xid, pid, marker, current, generation, replacement):
        # Only bounded X requests inside this section. No filesystem, Qt or
        # process lookups while other clients are unable to run X requests.
        if not self.fits(current) or not self.fits(replacement):
            raise Unavailable()
        self.lib.xcb_grab_server(self.conn)
        try:
            if self.pid(xid) != pid or self.marker(xid) != marker or self.icon(xid) != current:
                raise Changed()
            if marker is None and generation is not None:
                self._replace(xid, MARK, generation)
            if current != replacement:
                self._replace(xid, ICON, replacement)
            if self.icon(xid) != replacement:
                raise Unavailable()
            if generation is None:
                self._replace(xid, MARK, None)
            if self.marker(xid) != generation:
                raise Unavailable()
        finally:
            self.lib.xcb_ungrab_server(self.conn)
            self.lib.xcb_flush(self.conn)
