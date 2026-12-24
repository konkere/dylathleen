"""Read-only GUI feedback. A status never grants permission to modify a window."""
import json
import logging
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
LOG = logging.getLogger(__name__)
FEEDBACK_ERRORS = (OSError, KeyError, ValueError, TypeError, AttributeError, RecursionError)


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


def choice_token(key, digest):
    return token(key + '\0' + digest)


@dataclass(frozen=True)
class Closed:
    """No observed target for this selection, within one owner's lifetime."""
    digest: str
    owner: str

    def confirm(self, key):
        try:
            return _query(Scope(), {key: self.digest}).get(key) == self
        except FEEDBACK_ERRORS:
            return False


def _query(scope, choices):
    with scope.connect(b'windows') as client:
        client.settimeout(0.25)
        data = client.recv(65536)
        if not data:
            raise ConnectionResetError()
        report = json.loads(data)
    if report.get('pending') is not False:
        LOG.debug('Window observation pending' if report.get('pending') else 'Incomplete window report')
        return {}
    results = _results(report, choices)
    owner, closed = report.get('owner'), report.get('closed')
    if (report.get('truncated') is False and report.get('errors') == []
            and report.get('xres') is True and report.get('wm')
            and isinstance(owner, str) and owner and isinstance(closed, list)):
        observed = {row.get('key') for row in report['windows'].values()}
        tokens = set(closed)
        for key, digest in choices.items():
            if key not in observed and choice_token(key, digest) in tokens:
                results[key] = Closed(digest, owner)
        if results.keys() != choices.keys():
            LOG.debug('Missing or stale window decision')
    elif results.keys() != choices.keys():
        LOG.debug('Incomplete window report')
    return results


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
                results = _query(scope, choices)
                if not key or key in results:
                    current, _ = store.session_choices()
                    return {name: value for name, value in results.items() if current.get(name) == choices[name]}
        except FEEDBACK_ERRORS as error:
            LOG.debug('Window feedback unavailable (%s)', type(error).__name__)
        if not key or cancelled.wait(0.08):
            break
    return {}
