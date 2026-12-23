"""Private per-window write-ahead records. Never persist window titles or process environments."""
import json
import os
import re
import stat
from dataclasses import dataclass, asdict
from hashlib import sha256

from dylathleen.commons.icon_choices import _read, _write
from dylathleen.session.ipc import private
from dylathleen.session.pixels import validate
from dylathleen.session.x11 import MAX_ICON, Unavailable

BUDGET = 16 * 1024 * 1024
MAX_WINDOWS = 128
HASH = re.compile('[0-9a-f]{64}')


def fingerprint(data):
    return sha256(data).hexdigest() if data is not None else 'absent'


@dataclass(frozen=True)
class Record:
    xid: int
    pid: int
    start: int
    device: int
    inode: int
    key: str
    generation: str
    original: bytes | None
    choice: str
    expected: str
    previous: str = ''
    yielded: bool = False
    restoring: bool = False

    def encode(self, session):
        header = asdict(self)
        header['original'] = fingerprint(self.original)
        return json.dumps([session, header], separators=(',', ':')).encode() + b'\n' + (self.original or b'')

    @classmethod
    def decode(cls, data, session, xid):
        meta, separator, raw = data.partition(b'\n')
        owner, fields = json.loads(meta)
        if not separator or owner != session or not isinstance(fields, dict):
            raise ValueError()
        if fields.get('original') != fingerprint(raw or None):
            raise ValueError()
        fields['original'] = raw or None
        row = cls(**fields)
        if (row.xid != xid or any(type(n) is not int or n <= 0 for n in
                                  (row.xid, row.pid, row.start, row.device, row.inode))
                or type(row.yielded) is not bool or type(row.restoring) is not bool
                or not re.fullmatch('[0-9a-f]{32}', row.generation)
                or not all(HASH.fullmatch(s) for s in (row.key, row.choice, row.expected))
                or (row.previous not in ('', 'absent') and not HASH.fullmatch(row.previous))):
            raise ValueError()
        validate(row.original)
        return row


class Journal:
    def __init__(self, scope, server):
        self.session = [1, scope.key, server]
        self.path = scope.directory / (scope.key + '.windows')
        self.rows = {}
        self.invalid = set()
        self.path.mkdir(mode=0o700, exist_ok=True)
        fd = self.open()
        try:
            for name in os.listdir(fd):
                if re.fullmatch(r'\.[0-9a-f]{32}', name):
                    os.unlink(name, dir_fd=fd)
                elif re.fullmatch('[1-9][0-9]{0,9}', name):
                    xid = int(name)
                    try:
                        info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                        if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600:
                            raise ValueError()
                        data = _read(fd, name, MAX_ICON + 2048)
                        owner, _ = json.loads(data.partition(b'\n')[0])
                        if owner != self.session:
                            os.unlink(name, dir_fd=fd)
                            continue
                        row = Record.decode(data, self.session, xid)
                        self.check(row)
                        self.rows[xid] = row
                    except (OSError, ValueError, TypeError, RecursionError, Unavailable):
                        self.invalid.add(xid)
        finally:
            os.close(fd)

    def open(self):
        fd = os.open(private(self.path), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        info = os.fstat(fd)
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
            os.close(fd)
            raise Unavailable()
        return fd

    def check(self, row):
        others = [r for xid, r in self.rows.items() if xid != row.xid]
        if (row.xid in self.invalid or len(others) >= MAX_WINDOWS
                or sum(len(r.original or b'') for r in others) + len(row.original or b'') > BUDGET):
            raise Unavailable()

    def save(self, row):
        self.check(row)
        fd = self.open()
        try:
            _write(fd, str(row.xid), row.encode(self.session), replace=True)
            self.rows[row.xid] = row
            os.fsync(fd)
        finally:
            os.close(fd)

    def forget(self, xid):
        if xid not in self.rows:
            return
        fd = self.open()
        try:
            os.unlink(str(xid), dir_fd=fd)
            self.rows.pop(xid)
            os.fsync(fd)
        finally:
            os.close(fd)
