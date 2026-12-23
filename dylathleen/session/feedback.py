"""Read-only GUI feedback. A status never grants permission to modify a window."""
import json
import os
from hashlib import sha256
from time import monotonic

from dylathleen.commons.icon_choices import _read, _write
from dylathleen.session.ipc import Scope, private

ACTIVE = ('blocked', 'dynamic', 'direct')
RESET = ('blocked', 'dynamic', 'deferred', 'restored')


def token(key):
    return sha256(key.encode()).hexdigest()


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
                    results = {}
                    for row in report['windows'].values():
                        name = row.get('key')
                        if (row.get('reason') == 'eligible' and name in choices
                                and choices[name] == row.get('digest') and row.get('icon') in ACTIVE):
                            results.setdefault(name, set()).add(row['icon'])
                    if not key or key in results:
                        return {name: next(s for s in ACTIVE if s in found) for name, found in results.items()}
        except (OSError, TypeError, ValueError, KeyError, AttributeError, RecursionError):
            pass
        if not key or cancelled.wait(0.08):
            break
    return {}
