import json

from dylathleen.cli import __app_name__
from dylathleen.view.core.controller import GenericSoftwareManager


class CLIManager:

    def __init__(self, manager: GenericSoftwareManager):
        self.manager = manager

    def _print(self, msg: str):
        print('[{}] {}'.format(__app_name__, msg))

    def list_updates(self, output_format: str, with_status: bool = False):
        updates = self.manager.list_updates()
        incomplete = self.manager.updates_incomplete()

        json_output = output_format == 'json'

        if not updates and not json_output:
            self._print('AppImage update check incomplete' if incomplete else 'No updates available')
            return

        if not json_output:
            self._print('There are {} updates available:\n'.format(len(updates)))

            for idx, u in enumerate(updates):
                print('{}. Name: {}\tVersion: {}\tType: {}'.format(idx+1, u.name, u.version, u.type))
            if incomplete:
                self._print('AppImage update check incomplete')
        else:
            records = [u.__dict__ for u in updates]
            print(json.dumps({'updates': records, 'incomplete': incomplete} if with_status else records))
