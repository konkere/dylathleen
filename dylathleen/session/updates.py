"""One package report per profile, shared by every desktop session."""
import fcntl
import json
import logging
import os
import shutil
import sys
import time
from collections import Counter
from pathlib import Path
from subprocess import CompletedProcess, DEVNULL, PIPE, Popen, SubprocessError, TimeoutExpired
from tempfile import NamedTemporaryFile
from typing import List, Optional, Tuple

from PyQt5.QtCore import QProcess, QThread

from dylathleen import __app_name__, DISPLAY_NAME
from dylathleen.api.abstract.model import PackageUpdate
from dylathleen.commons.update_schedule import current_minutes
from dylathleen.session.ipc import active_update_directory
from dylathleen.view.core.tray_client import TRAY_CHECK_FILE
from dylathleen.view.util import resource
from dylathleen.view.util.translation import I18n, get_locale_keys

LOG = logging.getLogger(__name__)
CLI_NAME = f'{__app_name__}-cli'


def get_cli_path() -> str:
    sibling = os.path.join(os.path.dirname(os.path.abspath(sys.argv[0])), CLI_NAME)
    return sibling if os.access(sibling, os.X_OK) else shutil.which(CLI_NAME)


def execute(command, lock_fd=None, worker=None):
    with Popen(command, stdin=DEVNULL, stdout=PIPE, stderr=DEVNULL,
               pass_fds=() if lock_fd is None else (lock_fd,)) as process:
        if worker:
            worker.process = process
            if worker.isInterruptionRequested():
                process.kill()
        try:
            stdout, _ = process.communicate(timeout=300)
            return CompletedProcess(command, process.returncode, stdout)
        except TimeoutExpired:
            process.kill()
            raise
        finally:
            if worker:
                worker.process = None


def list_updates(logger: logging.Logger, *, lock_fd=None, worker=None) -> Optional[Tuple[List[PackageUpdate], bool, bool]]:
    cli_path = get_cli_path()
    if not cli_path:
        logger.warning('"%s" seems not to be installed', CLI_NAME)
        return None
    process = execute([cli_path, 'updates', '-f', 'json', '--with-status', '--system-snapshot'],
                      lock_fd, worker)
    if process.returncode:
        logger.warning('Command "%s updates" returned exit code %s', CLI_NAME, process.returncode)
        return None
    try:
        result = json.loads(process.stdout)
        incomplete = result['incomplete']
        review = result.get('review_required', False)
        if not (isinstance(result['updates'], list) and isinstance(incomplete, bool) and isinstance(review, bool)):
            raise ValueError
        updates = []
        for item in result['updates']:
            if not isinstance(item['type'], str) or not item['type']:
                raise ValueError
            updates.append(PackageUpdate(pkg_id=item['id'], name=item['name'], version=item['version'],
                                         pkg_type=item['type'], revision=item.get('revision')))
        return updates, incomplete, review
    except (ValueError, KeyError, TypeError):
        logger.warning('Command "%s updates" returned an invalid report', CLI_NAME)
        return None


def translations(locale):
    folder = resource.get_path('locale/tray')
    return I18n(*get_locale_keys(locale if isinstance(locale, str) else None, folder), *get_locale_keys('en', folder))


def _update_count_key(total, locale):
    if locale == 'ru' and not 11 <= total % 100 <= 14:
        if total % 10 == 1:
            return 'notification.update'
        if 2 <= total % 10 <= 4:
            return 'notification.updates.few'
    return 'notification.update' if total == 1 else 'notification.updates'


def message(state, i18n):
    summary = f"{i18n['tray.action.manage']} ({DISPLAY_NAME})"
    if state.get('failed'):
        return summary + '\n' + i18n['tray.warning.failed']
    counts = state.get('counts', {})
    total = sum(counts.values())
    if total:
        summary = i18n[_update_count_key(total, getattr(i18n, 'current_key', None))].format(total)
        if len(counts) > 1:
            for kind in sorted(counts, key=str.casefold):
                summary += f'\n  * {kind} ({counts[kind]})'
    if state.get('incomplete'):
        summary += '\n' + i18n['tray.warning.incomplete']
    if state.get('review'):
        summary += '\n' + i18n['tray.warning.appimage_review']
    return summary


def report(previous, result):
    """Distinguish failures and incomplete inventories from a successful empty check."""
    if result is None:
        return dict(previous, keys=previous.get('keys', []), failed=True), not previous.get('failed')
    updates, incomplete, review = result
    keys = {f'{up.type}:{up.id}:{up.version}' + (f':{up.name}:{up.revision}' if up.revision else '')
            for up in updates}
    changed = (keys.difference(previous.get('keys', ())) or (incomplete and not previous.get('incomplete'))
               or (review and not previous.get('review')))
    state = dict(keys=sorted(keys) if updates or not incomplete else previous.get('keys', []),
                 counts=dict(Counter(up.type for up in updates)), incomplete=incomplete, review=review,
                 updates=[up.as_dict() for up in updates])
    if not incomplete:
        state['last_complete'] = state['updates']
    else:
        state['last_complete'] = previous.get('last_complete', [])
    return state, bool(changed)


def notify(state, locale):
    QProcess.startDetached('notify-send', ['-a', DISPLAY_NAME, '-i', __app_name__, '--',
                                           message(state, translations(locale))])


def read_state(path):
    try:
        state = json.loads(path.read_bytes())
        if (isinstance(state, dict) and type(state['generation']) is int
                and 0 <= state.get('started', 0) <= state['checked'] <= time.monotonic() and isinstance(state['keys'], list)
                and all(isinstance(key, str) for key in state['keys'])
                and isinstance(state.get('counts', {}), dict)
                and all(type(n) is int and n > 0 for n in state.get('counts', {}).values())):
            return state
    except FileNotFoundError:
        pass
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        LOG.warning('Ignoring unreadable update report')
    return {}


def publish(path, state):
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(json.dumps(state).encode())
            stream.flush()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def finish_report(directory, started, result):
    """Serialize only publication. An earlier CLI can still be running when the GUI finishes."""
    path = directory / 'report.json'
    with (directory / 'report.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        previous = read_state(path)
        if previous.get('started', previous.get('checked', 0)) > started:
            return previous, False
        state, alert = report(previous, result)
        state.update(started=started, checked=time.monotonic(), generation=previous.get('generation', 0) + 1)
        publish(path, state)
        return state, alert


def manual_inventory(read):
    """Share an explicit full GUI check without running the CLI or showing a second notification."""
    # Keep the application context and HTTP client out of the resident session service.
    from dylathleen.api.abstract.controller import UpdateCheckStatus

    directory = active_update_directory()
    if not directory:
        return read()
    try:
        lock = (directory / 'updates.lock').open('a')
    except OSError:
        return read()
    with lock:
        started = time.monotonic()
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            # A timer or a simultaneous tray request can join this check. Changes
            # during the read still leave a marker for the next pass.
            Path(TRAY_CHECK_FILE).unlink(missing_ok=True)
        except BlockingIOError:
            # The GUI needs installed models, which an in-flight CLI cannot supply.
            pass
        except OSError:
            LOG.warning('Could not reserve the update check', exc_info=True)
        inventory = None
        try:
            inventory = read()
            return inventory
        finally:
            try:
                result = None
                if inventory is not None and inventory.installed is not None:
                    status = UpdateCheckStatus.from_inventory(inventory)
                    result = inventory.available_updates(), status.incomplete, status.review_required
                finish_report(directory, started, result)
            except (OSError, ValueError, TypeError, AttributeError):
                LOG.warning('Could not share the manual update check', exc_info=True)


class Check(QThread):
    """A short-lived worker. Never hold the icon store lock or block Qt on the CLI."""

    def __init__(self, directory, requested=None):
        super().__init__()
        self.directory = directory
        self.requested = requested
        self.state = {}
        self.alert = False
        self.delay = None
        self.busy = False
        self.minutes = None
        self.process = None
        self.retry_marker = False

    def cancel(self):
        self.requestInterruption()
        process = self.process
        if process:
            process.kill()

    def run(self):
        try:
            with (self.directory / 'updates.lock').open('a') as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    # Normally the atomic publication wakes us first. Recover if the owner dies.
                    self.busy = True
                    self.delay = 305
                    return
                self.minutes = current_minutes()
                if not self.isInterruptionRequested():
                    self.check(lock.fileno())
        except (OSError, ValueError, SubprocessError):
            LOG.warning('Could not schedule package updates', exc_info=True)
            self.delay = 300

    def check(self, fd):
        started = time.monotonic()
        path = self.directory / 'report.json'
        previous = self.state = read_state(path)
        generation = previous.get('generation', 0)
        interval = self.minutes * 60
        remaining = previous.get('checked', 0) + interval - time.monotonic()
        due = interval and (not previous or remaining <= 0)
        marker = Path(TRAY_CHECK_FILE)
        if not (due or self.requested == generation or (interval and marker.is_file())):
            self.delay = remaining if interval else None
            return
        # Consume BEFORE the CLI. All invalidations during this run leave one new marker.
        marker.unlink(missing_ok=True)
        try:
            result = list_updates(LOG, lock_fd=fd, worker=self)
        except (OSError, ValueError, SubprocessError):
            LOG.warning('Could not check package updates', exc_info=True)
            result = None
        if self.isInterruptionRequested():
            return
        self.state, self.alert = finish_report(self.directory, started, result)
        self.delay = self.state['checked'] + interval - time.monotonic() if interval else None
        self.retry_marker = bool(interval and marker.is_file())
