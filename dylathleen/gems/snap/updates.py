"""Share Snap Store candidates between the desktop and tray CLI."""
import fcntl
import json
import time
from pathlib import Path
from tempfile import NamedTemporaryFile

from dylathleen.api.paths import CACHE_DIR
from dylathleen.commons.update_schedule import version_cache_seconds


def revision(value):
    return str(value) if type(value) is int or isinstance(value, str) and value else None


class SnapUpdateCache:
    def __init__(self):
        self.path = Path(CACHE_DIR) / 'snap-updates.json'

    def _read(self):
        try:
            record = json.loads(self.path.read_text())
            if (isinstance(record, dict) and type(record.get('checked')) in (int, float)
                    and isinstance(record.get('candidates'), list) and isinstance(record.get('inventory'), list)):
                return record
        except (OSError, ValueError):
            pass
        return {}

    def _write(self, record):
        with NamedTemporaryFile(mode='w', dir=self.path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            try:
                json.dump(record, stream)
                stream.flush()
                temporary.replace(self.path)
            finally:
                temporary.unlink(missing_ok=True)

    @staticmethod
    def _matching_candidates(record, inventory):
        previous = {tuple(row) for row in record['inventory'] if isinstance(row, list)
                    and all(isinstance(value, str) for value in row)}
        unchanged = {(row[0], row[1]) for row in inventory if tuple(row) in previous}
        return [candidate for candidate in record['candidates'] if isinstance(candidate, dict)
                and isinstance(candidate.get('name'), str) and isinstance(candidate.get('id'), str)
                and (candidate['name'], candidate['id']) in unchanged]

    def _fresh_record(self):
        record = self._read()
        if record and 0 <= time.time() - record['checked'] < version_cache_seconds():
            return record
        return {}

    def candidates(self, client, installed, online):
        # The store response is valid for this set of active installations,
        # including their instance names and tracking channels.
        inventory = sorted([str(row.get(field) or '') for field in
                            ('name', 'id', 'revision', 'tracking-channel', 'status', 'cohort-key')]
                           for row in installed if row.get('id'))
        if not inventory:
            return [], True
        if not online:
            record = self._fresh_record()
            return (self._matching_candidates(record, inventory) if record else []), False
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.with_suffix('.lock').open('a') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                record = self._fresh_record()
                if record and record.get('inventory') == inventory:
                    return record['candidates'], True
                result = client.available_updates()
                if result is None:
                    return (self._matching_candidates(record, inventory) if record else []), False
                record = {'inventory': inventory, 'candidates': result, 'checked': time.time()}
                try:
                    self._write(record)
                except OSError as error:
                    client.logger.warning('Could not save Snap update candidates: %s', error)
                return result, True
        except OSError as error:
            client.logger.warning('Could not open Snap update cache: %s', error)
            result = client.available_updates()
            return result or [], result is not None
