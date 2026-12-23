"""Hold a real connection to the selected screen for exactly the lifetime of the owner."""
import ctypes as c

from PyQt5.QtCore import QSocketNotifier


class DisplayClosed(OSError):
    """The graphical session is over. Restarting cannot reopen it."""


class Display:
    def __init__(self, disconnected):
        lib = self.lib = c.CDLL('libxcb.so.1')
        lib.xcb_connect.restype = lib.xcb_get_setup.restype = lib.xcb_poll_for_event.restype = c.c_void_p
        screen = c.c_int()
        self.connection = c.c_void_p(lib.xcb_connect(None, c.byref(screen)))
        if lib.xcb_connection_has_error(self.connection):
            self.close()
            raise DisplayClosed('Cannot open X display')
        setup = c.c_void_p(lib.xcb_get_setup(self.connection))
        if not 0 <= screen.value < lib.xcb_setup_roots_length(setup):
            self.close()
            raise DisplayClosed('Invalid X screen')
        self.screen = screen.value
        self.handle = None
        self.disconnected = disconnected
        self.reader = QSocketNotifier(lib.xcb_get_file_descriptor(self.connection), QSocketNotifier.Read)
        self.reader.activated.connect(self.read)

    def read(self):
        if not self.reader.isEnabled():
            return
        while event := self.lib.xcb_poll_for_event(self.connection):
            if self.handle:
                self.handle(c.string_at(event, 32))
            self.lib.free(c.c_void_p(event))
        if self.lib.xcb_connection_has_error(self.connection):
            self.reader.setEnabled(False)
            self.disconnected()

    def close(self):
        if hasattr(self, 'reader'):
            self.reader.setEnabled(False)
        self.lib.xcb_disconnect(self.connection)
