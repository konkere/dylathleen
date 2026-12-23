"""Own only verified changes to an individual task's _NET_WM_ICON."""
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from secrets import token_hex

from dylathleen.commons.window_files import DirectoryError
from dylathleen.session.feedback import Blocked, RESET, publish, token
from dylathleen.session.identity import client, same_session
from dylathleen.session.journal import Journal, Record, fingerprint
from dylathleen.session.pixels import committed, selected, validate
from dylathleen.session.x11 import Changed, InvalidProperty, Unavailable

FAILURES = (Unavailable, OSError, ValueError, TypeError, KeyError, StopIteration, IndexError)


class Rejected(Unavailable):
    def __init__(self, code):
        self.reason = Blocked(code)


@contextmanager
def checking(code):
    try:
        yield
    except (DirectoryError, Rejected, Changed, InvalidProperty):
        raise
    except FAILURES as error:
        raise Rejected(code) from error


def process(pid, ticks):
    with checking('verification'):
        proc = Path('/proc') / str(pid)
        start, path, identity = client(proc)
        if start != ticks or not same_session(proc, path.startswith('/app/')):
            raise Changed()
        return identity


class Overrides:
    def __init__(self, x, scope, store):
        self.x = x
        self.store = store
        self.journal = Journal(scope, x.server())
        self.status = {}
        self.failures = {}
        self.scope = scope

    def live(self, row):
        if (self.x.pid(row.xid) != row.pid or
                process(row.pid, row.start) != (row.device, row.inode)):
            raise Changed()

    def forget(self, xid):
        self.status.pop(xid, None)
        self.failures.pop(xid, None)
        try:
            self.journal.forget(xid)
        except OSError:
            self.status[xid] = 'blocked'
            self.failures[xid] = Blocked('journal')

    def restore(self, row):
        # The installation may have just been removed. Only the exact original
        # process, executable and window generation can receive its own bytes.
        xid = row.xid
        try:
            self.live(row)
            marker = self.x.marker(xid)
            current = self.x.icon(xid)
            restored = 'restored' if row.original is not None else 'deferred'
            if marker != row.generation.encode():
                if marker is None and (current == row.original or row.restoring):
                    self.forget(xid)
                    return restored if current == row.original else 'dynamic'
                return 'blocked'
            ours = not row.yielded and (fingerprint(current) in (row.expected, row.previous)
                                        or (row.restoring and current == row.original))
            if not row.restoring:
                self.journal.save(replace(row, restoring=True))
            self.live(row)
            self.x.exchange(xid, row.pid, marker, current, None, row.original if ours else current)
            self.forget(xid)
            if not ours:
                return 'dynamic'
            return restored
        except FAILURES:
            return 'blocked'

    def retain(self, choices):
        wanted = {token(key) for key in choices}
        results = {}
        for row in list(self.journal.rows.values()):
            if row.key not in wanted:
                outcome = self.restore(row)
                results.setdefault(row.key, set()).add(outcome)
        if results:
            outcomes = {key: next(s for s in RESET if s in statuses) for key, statuses in results.items()}
            try:
                publish(self.scope, outcomes)
            except (OSError, ValueError):
                pass

    def update(self, xid, proof, confirm):
        self.failures.pop(xid, None)
        try:
            self.status[xid] = self.apply(xid, proof, confirm)
            return
        except DirectoryError as error:
            reason = Blocked.directory(error)
        except Rejected as error:
            reason = error.reason
        except Changed:
            reason = Blocked('verification')
        except InvalidProperty:
            reason = Blocked('property')
        except Unavailable:
            reason = Blocked('x11')
        except FAILURES:
            reason = Blocked('blocked')
        self.status[xid] = 'blocked'
        self.failures[xid] = reason

    def save(self, row):
        with checking('journal'):
            self.journal.save(row)

    def apply(self, xid, proof, confirm):
        key, digest = proof['key'], proof['digest']
        owner = token(key)
        row = self.journal.rows.get(xid)
        pid, ticks = proof['pid'], proof['start']
        # A new choice can arrive after the previous owner removed the tag
        # but before it unlinked the record. Finish that reset first.
        if row and row.restoring:
            if self.restore(row) == 'blocked' or xid in self.journal.rows:
                raise Rejected('journal')
            row = None
        marker = self.x.marker(xid)
        current = self.x.icon(xid)
        with checking('property'):
            validate(current)
        if not self.x.fits(current):
            raise Rejected('property')
        actual = fingerprint(current)
        if row:
            self.live(row)
            if (row.pid, row.start, row.key) != (pid, ticks, owner):
                raise Changed()
            if marker != row.generation.encode():
                # Crash after preparing the first write, before placing its tag.
                if marker is not None or not row.previous or current != row.original:
                    raise Changed()
            elif not row.yielded and actual == row.expected:
                if row.previous:
                    row = replace(row, previous='')
                    self.save(row)
                if row.choice == digest:
                    return 'direct'
            elif row.yielded or actual != row.previous:
                if not row.yielded:
                    row = replace(row, yielded=True, previous='')
                    self.save(row)
                if row.choice == digest:
                    return 'dynamic'
                # A new explicit choice supersedes our yield. The client's
                # latest version now becomes the original for this generation.
                row = replace(row, original=current)
        elif marker is not None:
            raise Changed()

        with checking('stored'):
            replacement = selected(self.store, key, digest)
        if not self.x.fits(replacement):
            raise Rejected('property')
        device, number = process(pid, ticks)
        next_row = Record(xid, pid, ticks, device, number, owner, row.generation if row else token_hex(16),
                          row.original if row else current, digest, fingerprint(replacement), actual)
        self.save(next_row)
        with checking('stored'), committed(self.store, key, digest):
            with checking('verification'):
                if not confirm(xid, proof):
                    raise Changed()
                self.live(next_row)
            with checking('x11'):
                self.x.exchange(xid, pid, marker, current, next_row.generation.encode(), replacement)
        self.save(replace(next_row, previous=''))
        return 'direct'
