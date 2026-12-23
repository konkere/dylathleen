"""Read-only GUI feedback. A status never grants permission to modify a window."""
import json
import os
from dataclasses import dataclass
from hashlib import sha256
from time import monotonic

from dylathleen.commons.icon_choices import _read, _write
from dylathleen.commons.window_files import DirectoryError, _check_store
from dylathleen.session.ipc import Scope, private

ACTIVE = ('blocked', 'dynamic', 'direct')
RESET = ('blocked', 'dynamic', 'deferred', 'restored')
REASONS = ('writable', 'private', 'owner', 'directory', 'stored', 'journal', 'property',
           'verification', 'x11', 'blocked')


@dataclass(frozen=True)
class Blocked:
    """Optional detail for an existing blocked result. Never a fallback signal."""
    code: str
    path: str = ''
    details: str = ''

    @classmethod
    def directory(cls, error):
        if error.boundary:
            return cls('private', str(error.boundary.path),
                       f'{error.boundary.details}\n{error.path} ({error.details})')
        return cls(error.reason, str(error.path), error.details)

    @classmethod
    def read(cls, data):
        if isinstance(data, dict) and data.get('code') in REASONS:
            path, details = data.get('path', ''), data.get('details', '')
            if all(isinstance(s, str) and len(s) <= 8192 for s in (path, details)):
                return cls(data['code'], path, details)
        return cls('blocked')


def _results(report, choices):
    results = {}
    for row in report['windows'].values():
        name, status = row.get('key'), row.get('icon')
        if (row.get('reason') != 'eligible' or name not in choices
                or choices[name] != row.get('digest') or status not in ACTIVE):
            continue
        value = Blocked.read(row.get('icon_error')) if status == 'blocked' else status
        # Prefer an actionable directory error if several windows are blocked.
        rank = REASONS.index(value.code) if isinstance(value, Blocked) else len(REASONS) + ACTIVE.index(status)
        if name not in results or rank < results[name][0]:
            results[name] = rank, value
    return {name: pair[1] for name, pair in results.items()}


def token(key):
    return sha256(key.encode()).hexdigest()


def storage_issue(store):
    """Report a known refusal even when no window exists. Never authorize a write."""
    try:
        with store._directory(blocking=False) as fd:
            if fd is not None:
                _check_store(fd)
    except DirectoryError as error:
        return Blocked.directory(error)
    except (OSError, ValueError):
        # A busy index is not evidence that the directory is unsafe.
        return None


def publish(scope, outcomes):
    # The last reset can immediately stop the session. Leave a small receipt
    # for the worker that requested it, without keeping the service alive.
    fd = os.open(private(scope.directory), os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        data = json.dumps([monotonic(), outcomes]).encode()
        _write(fd, scope.key + '.reset', data, replace=True)
    finally:
        os.close(fd)


def receipt(scope, key, since):
    fd = os.open(private(scope.directory), os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        when, results = json.loads(_read(fd, scope.key + '.reset', 32768))
        outcome = results.get(token(key))
        if since <= when <= monotonic() and outcome in RESET:
            return outcome
    finally:
        os.close(fd)


def statuses(store, key, since, cancelled):
    """Called from the existing window worker, never from the GUI thread."""
    try:
        scope = Scope()
        choices, _ = store.session_choices()
    except (OSError, KeyError, ValueError):
        return {}
    reset = key and key not in choices
    # A confirmed selection and the owner's inotify event can race. Allow
    # activation to complete before considering the legacy GTK fallback.
    for attempt in range(12 if key else 1):
        try:
            if reset:
                outcome = receipt(scope, key, since)
                if outcome:
                    return {key: outcome}
            else:
                with scope.connect(b'windows') as client:
                    client.settimeout(0.25)
                    report = json.loads(client.recv(65536))
                if not report.get('pending'):
                    results = _results(report, choices)
                    if not key or key in results:
                        return results
        except (OSError, TypeError, ValueError, KeyError, AttributeError, RecursionError):
            pass
        if not key or cancelled.wait(0.08):
            break
    return {}
