"""Event-driven window tracking and reversible icon choices for the session owner."""
import json
import struct
import sys
from dataclasses import asdict
from pathlib import Path
from secrets import token_hex

from PyQt5.QtCore import QProcess, QTimer

from dylathleen.session.feedback import choice_token, token
from dylathleen.session.identity import Installation, identify, stamp
from dylathleen.session.x11 import MARK, Unavailable, X11
from dylathleen.session.overrides import Overrides

DESTROY, UNMAP, MAP, PROPERTY = 17, 18, 19, 28
CLIENTS = '_NET_CLIENT_LIST'
WM = '_NET_SUPPORTING_WM_CHECK'
TYPE = '_NET_WM_WINDOW_TYPE'
STATE = '_NET_WM_STATE'


def inspect(x, xid, installations, choices):
    try:
        kinds = x.prop(xid, TYPE, 'ATOM')
        if kinds and kinds[0] == x.atoms[TYPE + '_DOCK']:
            return 'dock', None
        if (x.overridden(xid) or (kinds is not None and kinds != (x.atoms[TYPE + '_NORMAL'],))
                or x.prop(xid, 'WM_TRANSIENT_FOR', 'WINDOW', 1) is not None
                or x.atoms[STATE + '_SKIP_TASKBAR'] in (x.prop(xid, STATE, 'ATOM') or ())):
            return 'non-task', None
        wm_class = x.prop(xid, 'WM_CLASS', 'STRING', 256)
        if (not wm_class or not wm_class.endswith(b'\0') or wm_class.count(b'\0') != 2
                or not wm_class.split(b'\0')[1]):
            return 'class', None
    except Unavailable:
        return 'unavailable', None
    try:
        pid = x.pid(xid)
        reason, proof = identify(pid, installations, choices)
        if proof and x.pid(xid) != pid:
            return 'changed', None
        return reason, proof
    except Unavailable:
        return 'xres', None


class Windows:
    def __init__(self, display, watch, scope=None, store=None):
        self.display = display
        self.owner = token_hex(16)
        self.watch = watch
        self.x = X11(display)
        self.overrides = Overrides(self.x, scope, store) if scope and self.x.xres else None
        self.root_atoms = {self.x.atoms[name] for name in (CLIENTS, WM)}
        self.client_atoms = {self.x.atoms[name] for name in
                             (TYPE, STATE, 'WM_CLASS', 'WM_TRANSIENT_FOR', 'WM_HINTS', '_NET_WM_ICON', '_NET_WM_PID', MARK)}
        self.clients = set()
        self.pending = set()
        self.results = {}
        self.paths = set()
        self.stamps = {}
        self.choices = {}
        self.entries = []
        self.errors = []
        self.worker = self.wm = None
        self.rescan = self.again = False
        self.batch = QTimer()
        self.batch.setSingleShot(True)
        self.batch.timeout.connect(self.flush)
        self.timeout = QTimer()
        self.timeout.setSingleShot(True)
        self.timeout.timeout.connect(self.abort)
        self.retry = QTimer()
        self.retry.setSingleShot(True)
        self.retry.timeout.connect(self.retry_inventory)
        self.retries = 0
        self.x.subscribe(self.x.root)
        display.handle = self.event
        self.snapshot()
        if self.overrides:
            for xid in list(self.overrides.journal.rows):
                if not self.subscribe(xid, True):
                    self.overrides.forget(xid)
        display.read()

    def schedule(self):
        if not self.batch.isActive():
            self.batch.start(35)

    def event(self, data):
        # SendEvent is not proof of a server-side transition.
        event = data[0]
        if event == PROPERTY:
            xid, atom = struct.unpack_from('=II', data, 4)
            if ((xid == self.x.root and atom in self.root_atoms)
                    or (xid == self.wm and atom == self.x.atoms[WM])):
                self.rescan = True
                if atom == self.x.atoms[WM]:
                    self.results.clear()
                    self.pending.update(self.clients)
            elif xid in self.clients and atom in self.client_atoms:
                self.results.pop(xid, None)
                self.pending.add(xid)
            else:
                return
        elif event in (DESTROY, UNMAP, MAP):
            xid = struct.unpack_from('=I', data, 8)[0]
            self.results.pop(xid, None)
            if event == DESTROY:
                if self.overrides:
                    self.overrides.forget(xid)
                self.clients.discard(xid)
                self.pending.discard(xid)
                self.rescan = True
            elif xid in self.clients:
                self.pending.add(xid)
        else:
            return
        self.schedule()

    def subscribe(self, xid, enable):
        try:
            self.x.subscribe(xid, enable)
            return True
        except Unavailable:
            return False

    def snapshot(self):
        x = self.x
        self.rescan = False
        self.complete = False
        try:
            wm, = x.prop(x.root, WM, 'WINDOW', 1) or (None,)
            if not wm or wm == x.root or x.prop(wm, WM, 'WINDOW', 1) != (wm,):
                raise Unavailable()
            listed = x.prop(x.root, CLIENTS, 'WINDOW', 4096)
            clients = set(listed or ())
            clients.difference_update((0, wm, x.root))
            self.complete = listed is not None and len(clients) == len(listed)
        except (Unavailable, ValueError):
            wm, clients = None, set()
        if self.wm != wm:
            if self.wm:
                self.subscribe(self.wm, False)
            self.wm = wm
            if wm:
                self.subscribe(wm, True)
            self.results.clear()
            self.pending.update(clients)
        for xid in self.clients - clients:
            if not self.overrides or xid not in self.overrides.journal.rows:
                self.subscribe(xid, False)
            self.results.pop(xid, None)
        for xid in clients - self.clients:
            if self.subscribe(xid, True):
                self.pending.add(xid)
            else:
                self.complete = False
                clients.remove(xid)
        self.clients = clients
        self.pending.intersection_update(clients)

    def flush(self):
        if self.rescan:
            self.snapshot()
        if not self.worker:
            # Yield between batches even when the initial client list is large.
            for _ in range(min(24, len(self.pending))):
                if self.rescan or not self.pending:
                    break
                xid = self.pending.pop()
                reason, proof = inspect(self.x, xid, self.entries, self.choices)
                self.results[xid] = reason, proof
                if self.overrides:
                    if proof:
                        self.overrides.update(xid, proof, self.before_write)
                    elif (not self.errors and reason in ('unmatched', 'unselected', 'non-task', 'dock')
                          and xid in self.overrides.journal.rows):
                        self.overrides.restore(self.overrides.journal.rows[xid])
            if self.pending:
                self.schedule()
        # Waiting for replies can have drained the socket into XCB's internal queue.
        self.display.read()

    def configure(self, choices, force=False):
        if self.overrides:
            self.overrides.retain(choices)
        if choices == self.choices and not force:
            return
        changed = self.choices.keys() != choices.keys()
        self.choices = choices
        if not self.x.xres or (not changed and not force):
            self.pending.update(self.clients)
            self.results.clear()
            self.schedule()
            return
        self.retry.stop()
        self.retries = 0
        self.reload()

    def retry_inventory(self):
        self.retries += 1
        self.reload()

    def reload(self):
        self.entries.clear()
        self.results.clear()
        self.pending.update(self.clients)
        if self.worker:
            self.again = True
            return
        self.again = False
        process = self.worker = QProcess()
        process.finished.connect(lambda status, _: self.loaded(process, status))
        process.errorOccurred.connect(lambda error: self.failed(process, error))
        # The DEB uses an isolated interpreter with a private import root.
        package = str(Path(__file__).resolve().parents[2])
        process.start(sys.executable, ['-IB', '-c', 'import runpy, sys; sys.path.insert(0, sys.argv[1]); '
                                       'runpy.run_module("dylathleen.session.inventory", run_name="__main__")', package])
        if self.worker is not process:
            return
        process.write(json.dumps(list(self.choices)).encode())
        process.closeWriteChannel()
        self.timeout.start(20000)

    def failed(self, process, code):
        if code == QProcess.FailedToStart:
            self.loaded(process, 1)

    def loaded(self, process, status):
        if self.worker is not process:
            return
        self.worker = None
        self.timeout.stop()
        process.deleteLater()
        if self.again:
            self.configure(self.choices, True)
            return
        self.errors = ['inventory']
        if not status and process.exitStatus() == QProcess.NormalExit:
            try:
                data = json.loads(bytes(process.readAllStandardOutput()))
                self.paths = set(map(Path, data['paths']))
                self.stamps = {Path(p): value for p, value in data['paths'].items()}
                self.entries = [Installation(**item) for item in data['entries']]
                self.errors = data['errors']
                self.watch()
                if any(stamp(path) != data['paths'][str(path)] for path in self.paths):
                    self.errors = ['changed']
                    self.entries.clear()
            except (ValueError, KeyError, TypeError):
                self.entries.clear()
        if self.errors and self.retries < 2:
            self.retry.start(1000 << self.retries)
        self.schedule()

    def abort(self):
        if self.worker:
            self.worker.kill()

    def confirm(self, xid, proof):
        # A cached positive decision alone is never permission to act on an XID.
        if self.rescan or self.worker or xid not in self.clients or xid in self.pending:
            return False
        return inspect(self.x, xid, self.entries, self.choices) == ('eligible', proof)

    def before_write(self, xid, proof):
        if not all(stamp(path) == value for path, value in self.stamps.items()) or not self.confirm(xid, proof):
            return False
        # Synchronous X replies can queue a destroy or a change to the client
        # list while the original is being journalled. Revisit after snapshot.
        self.display.read()
        if self.rescan and xid in self.clients:
            self.pending.add(xid)
        return xid in self.clients and xid not in self.pending and not self.rescan

    def closed_choices(self, rows, remaining):
        # A missing row is not a negative result. Exclude unresolved clients,
        # incomplete inventories and windows still owned across a WM restart.
        if (not self.complete or not self.overrides or self.overrides.journal.invalid
                or rows.keys() != self.clients or any(row['reason'] not in
                    ('eligible', 'unmatched', 'unselected', 'dock', 'non-task') for row in rows.values())
                or any(stamp(path) != value for path, value in self.stamps.items())):
            return []
        observed = {row.get('key') for row in rows.values()}
        held = {record.key for record in self.overrides.journal.rows.values()}
        known = {entry.key for entry in self.entries}
        closed = []
        for key, digest in self.choices.items():
            if key in known and key not in observed and token(key) not in held:
                remaining -= 68
                if remaining < 0:
                    return []
                closed.append(choice_token(key, digest))
        return closed

    def report(self):
        # Fixed-size diagnostic reply for a local, authenticated peer only.
        rows = {}
        remaining = 60000
        for xid, (reason, proof) in self.results.items():
            if proof and not self.confirm(xid, proof):
                reason, proof = 'changed', None
            row = dict(reason=reason, **(proof or {}))
            if proof and self.overrides:
                row['icon'] = self.overrides.status.get(xid, 'blocked')
            remaining -= len(json.dumps(row)) + 20
            if remaining < 0:
                break
            rows[xid] = row
        self.display.read()
        # XCB may have queued a destroy, remap or change during validation.
        rows = {xid: row for xid, row in rows.items() if xid in self.results and not self.rescan}
        # Reserve space for all original decisions first. Diagnostic detail
        # must never displace another window's blocked or dynamic status.
        if self.overrides:
            for xid, row in rows.items():
                error = self.overrides.failures.get(xid)
                if row.get('icon') == 'blocked' and error:
                    detail = asdict(error)
                    size = len(json.dumps(detail)) + 20
                    if size <= remaining:
                        row['icon_error'] = detail
                        remaining -= size
        report = dict(xres=self.x.xres, wm=self.wm, windows=rows, truncated=len(rows) < len(self.results),
                      pending=bool(self.worker or self.pending or self.rescan or self.retry.isActive()), errors=self.errors)
        if not (report['pending'] or report['truncated'] or self.errors) and self.wm and self.x.xres:
            report.update(owner=self.owner, closed=self.closed_choices(rows, remaining))
        return report

    def close(self):
        self.batch.stop()
        self.retry.stop()
        self.timeout.stop()
        self.display.handle = None
        if self.overrides:
            self.overrides.retain({})
        if self.worker:
            process, self.worker = self.worker, None
            process.kill()
            process.waitForFinished(1000)
            process.deleteLater()
        for xid in self.clients | {self.x.root, self.wm}:
            if xid:
                self.subscribe(xid, False)
