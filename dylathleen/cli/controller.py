import json
from dataclasses import asdict

from dylathleen.cli import __app_name__
from dylathleen.daemon.inventory import load
from dylathleen.view.core.controller import GenericSoftwareManager


class CLIManager:

    def __init__(self, manager: GenericSoftwareManager):
        self.manager = manager

    def _print(self, msg: str):
        print('[{}] {}'.format(__app_name__, msg))

    def list_updates(self, output_format: str, with_status: bool = False, use_system_snapshot: bool = False):
        updates = (self.manager.list_updates(system_snapshot=load()) if use_system_snapshot
                   else self.manager.list_updates())
        status = self.manager.update_check_status()
        status_message = ('AppImage source or build variant needs review' if status.review_required else
                          'AppImage update check incomplete')

        json_output = output_format == 'json'

        if not updates and not json_output:
            self._print(status_message if status.incomplete else 'No updates available')
            return

        if not json_output:
            self._print('There are {} updates available:\n'.format(len(updates)))

            for idx, u in enumerate(updates):
                version = f'{u.version} (rev {u.revision})' if u.revision else u.version
                print('{}. Name: {}\tVersion: {}\tType: {}'.format(idx+1, u.name, version, u.type))
            if status.incomplete:
                self._print(status_message)
        else:
            records = [u.as_dict() for u in updates]
            print(json.dumps({'updates': records, **asdict(status)} if with_status else records))
