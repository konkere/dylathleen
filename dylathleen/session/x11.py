"""Small read-only EWMH and X-Resource 1.2 client on the session's XCB connection."""
import ctypes as c
import struct

ATOMS = ('WINDOW', 'ATOM', 'STRING', 'WM_CLASS', 'WM_TRANSIENT_FOR', 'WM_HINTS',
         '_NET_CLIENT_LIST', '_NET_SUPPORTING_WM_CHECK', '_NET_WM_WINDOW_TYPE',
         '_NET_WM_WINDOW_TYPE_NORMAL', '_NET_WM_WINDOW_TYPE_DOCK', '_NET_WM_STATE',
         '_NET_WM_STATE_SKIP_TASKBAR', '_NET_WM_ICON', '_NET_WM_PID')
PROPERTY_CHANGE = 1 << 22
STRUCTURE_NOTIFY = 1 << 17
CW_EVENT_MASK = 1 << 11
PID_MASK = 2


class Unavailable(Exception):
    """Missing reply, BadWindow, malformed or oversized property."""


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

    def subscribe(self, xid, enable=True):
        mask = PROPERTY_CHANGE | (STRUCTURE_NOTIFY if xid != self.root else 0)
        value = c.c_uint32(mask if enable else 0)
        seq = self.lib.xcb_change_window_attributes_checked(self.conn, xid, CW_EVENT_MASK, c.byref(value))
        error = self.lib.xcb_request_check(self.conn, seq)
        if error:
            self.lib.free(c.c_void_p(error))
            raise Unavailable()

    def overridden(self, xid):
        reply = self.reply(self.lib.xcb_get_window_attributes(self.conn, xid), 3)
        return bool(reply[27])

    def prop(self, xid, name, kind, limit=64):
        seq = self.lib.xcb_get_property(self.conn, 0, xid, self.atoms[name], 0, 0, limit)
        reply = self.reply(seq, limit)
        actual, remaining, count = struct.unpack_from('=III', reply, 8)
        if not actual:
            return None
        fmt = 8 if kind == 'STRING' else 32
        if (actual != self.atoms[kind] or remaining or reply[1] != fmt
                or len(reply) != 32 + 4 * ((count * fmt + 31) // 32)):
            raise Unavailable()
        if fmt == 8:
            return reply[32:32 + count]
        return struct.unpack_from(f'={count}I', reply, 32)
