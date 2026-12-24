"""Watch names, including atomic replacements and missing or recreated directories."""
import ctypes as c
import os
import struct
from collections import defaultdict

from PyQt5.QtCore import QSocketNotifier

EVENT = struct.Struct('iIII')
CLOSE_WRITE, MOVED_FROM, MOVED_TO, CREATE, DELETE = 8, 64, 128, 256, 512
DELETE_SELF, MOVE_SELF, OVERFLOW, IGNORED = 1024, 2048, 16384, 32768
MASK = CLOSE_WRITE | MOVED_FROM | MOVED_TO | CREATE | DELETE | DELETE_SELF | MOVE_SELF


class Watch:
    def __init__(self, changed):
        self.changed = changed
        self.lib = c.CDLL(None, use_errno=True)
        self.fd = self.lib.inotify_init1(os.O_CLOEXEC | os.O_NONBLOCK)
        if self.fd < 0:
            raise OSError(c.get_errno(), 'Cannot watch session files')
        self.reader = QSocketNotifier(self.fd, QSocketNotifier.Read)
        self.reader.activated.connect(self.read)
        self.names = {}

    def set(self, paths):
        # A missing parent will produce an event on its nearest existing ancestor.
        names = defaultdict(list)
        for path, group in paths.items():
            while path.parent != path:
                wd = self.lib.inotify_add_watch(self.fd, os.fsencode(path.parent), MASK)
                if wd >= 0:
                    names[wd].append((None if group == 'inventory' and path.name == '*' else path.name, group))
                    break
                path = path.parent
        for wd in self.names.keys() - names.keys():
            self.lib.inotify_rm_watch(self.fd, wd)
        self.names = names

    def read(self):
        groups = set()
        try:
            data = os.read(self.fd, 65536)
        except BlockingIOError:
            return
        offset = 0
        while offset < len(data):
            wd, mask, _, size = EVENT.unpack_from(data, offset)
            offset += EVENT.size
            name = os.fsdecode(data[offset:offset + size].rstrip(b'\0'))
            offset += size
            if mask & OVERFLOW:
                groups.add('all')
            for target, group in self.names.get(wd, ()):
                if mask & (MOVE_SELF | DELETE_SELF | IGNORED) or name == target or target is None:
                    groups.add(group)
                elif target == 'choices-v1.json' and name.startswith('.window-') and name.endswith('.json'):
                    groups.add('journal')
        if groups:
            self.changed(groups)

    def close(self):
        self.reader.setEnabled(False)
        os.close(self.fd)
