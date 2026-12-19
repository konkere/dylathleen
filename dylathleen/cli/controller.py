import json
import time
from dataclasses import asdict

from dylathleen.cli import __app_name__
from dylathleen.commons.update_schedule import version_cache_seconds
from dylathleen.daemon.inventory import load
from dylathleen.view.core.controller import GenericSoftwareManager


def system_snapshot():
    """A missing or expired service report cannot confirm an empty update list."""
    report = load()
    errors = dict(report.get('errors', {}))
    checked = report.get('checked')
    fresh = type(checked) in (float, int) and 0 <= time.time() - checked < version_cache_seconds()
    for backend, key in (('bin', 'bins'), ('debget', 'debget')):
        if key not in report:
            errors.setdefault(backend, 'System inventory unavailable.')
    stale = set(report.get('stale', ()))
    if not fresh:
        stale.update('bin:' + key for key, entry in report.get('bins', {}).items() if not entry.get('pinned'))
        stale.update('debget:' + name for name, row in report.get('debget', {}).items()
                     if row[1] == 'installed' and 'debget:' + name not in report.get('unsupported', ()))
    return {**report, 'errors': errors, 'stale': sorted(stale)}


class CLIManager:

    def __init__(self, manager: GenericSoftwareManager):
        self.manager = manager

    def _print(self, msg: str):
        print('[{}] {}'.format(__app_name__, msg))

    def list_updates(self, output_format: str, with_status: bool = False, use_system_snapshot: bool = False):
        updates = (self.manager.list_updates(system_snapshot=system_snapshot()) if use_system_snapshot
                   else self.manager.list_updates())
        status = self.manager.update_check_status()
        json_output = output_format == 'json'

        if not json_output:
            if updates:
                self._print('There are {} updates available:\n'.format(len(updates)))
            elif not status.incomplete:
                self._print('No updates available')

            for idx, u in enumerate(updates):
                version = f'{u.version} (rev {u.revision})' if u.revision else u.version
                print('{}. Name: {}\tVersion: {}\tType: {}'.format(idx+1, u.name, version, u.type))
            for issue in status.issues:
                scope = f" ({issue['scope']})" if issue['scope'] else ''
                self._print(f"{issue['backend']} · {issue['name']}{scope}: {issue['status']} ({issue['reason']})")
            if status.incomplete:
                self._print('Update check incomplete')
            if status.review_required:
                self._print('AppImage source or build variant needs review')
        else:
            records = [u.as_dict() for u in updates]
            report = asdict(status)
            if not status.issues:
                report.pop('issues')
            print(json.dumps({'updates': records, **report} if with_status else records))
