import socket
from logging import Logger
from time import monotonic
from typing import Optional, List

from requests import RequestException, Session
from requests.adapters import HTTPAdapter
from urllib3.connection import HTTPConnection
from urllib3.connectionpool import HTTPConnectionPool

from dylathleen.commons.icons import read_response
from dylathleen.commons.system import run_cmd
from dylathleen.gems.snap.snap import INSTANCE

URL_BASE = 'http://snapd/v2'
LOCAL_TIMEOUT = (3, 5)
STORE_TIMEOUT = (3, 30)


class ChangeNotFound(Exception):
    pass


class SnapdConnection(HTTPConnection):
    def __init__(self):
        super().__init__('localhost')

    def connect(self):
        with_socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            with_socket.settimeout(self.timeout)
            with_socket.connect('/run/snapd.socket')
        except OSError:
            with_socket.close()
            raise
        self.sock = with_socket


class SnapdConnectionPool(HTTPConnectionPool):
    def __init__(self):
        super().__init__('localhost')

    def _new_conn(self):
        return SnapdConnection()


class SnapdAdapter(HTTPAdapter):
    def __init__(self):
        super().__init__()
        self.snapd_pool = SnapdConnectionPool()

    def get_connection(self, url, proxies=None):
        return self.snapd_pool

    def get_connection_with_tls_context(self, request, verify, proxies=None, cert=None):
        # Requests >= 2.32 uses this hook in place of get_connection.
        return self.snapd_pool

    def close(self):
        self.snapd_pool.close()
        super().close()


class SnapdClient:
    def __init__(self, logger: Logger):
        self.logger = logger
        self.session = Session()
        self.session.trust_env = False
        self.session.mount('http://snapd/', SnapdAdapter())

    def _get(self, path, result_type, params=None, timeout=LOCAL_TIMEOUT, allow_missing=False,
             change_lookup=False):
        try:
            with self.session.get(f'{URL_BASE}/{path}', params=params, timeout=timeout) as response:
                payload = response.json()
                if change_lookup and response.status_code == 404:
                    raise ChangeNotFound(path)
                if allow_missing and response.status_code == 404:
                    result = payload.get('result') if isinstance(payload, dict) else None
                    if isinstance(result, dict) and result.get('kind') == 'snap-not-found':
                        return []
                response.raise_for_status()
                if isinstance(payload, dict) and payload.get('status-code') == 200:
                    result = payload.get('result')
                    if isinstance(result, result_type):
                        return result
                self.logger.warning('Unexpected snapd response for %s', path)
        except (RequestException, ValueError) as error:
            self.logger.warning('Could not query snapd (%s): %s', path, error)
        return None

    def icon(self, instance, limit, cancelled):
        """Read only the fixed binary icon endpoint through the Unix socket."""
        if not INSTANCE.fullmatch(instance) or cancelled.is_set():
            return
        deadline = monotonic() + sum(LOCAL_TIMEOUT)
        try:
            with self.session.get(f'{URL_BASE}/icons/{instance}/icon', timeout=LOCAL_TIMEOUT,
                                  stream=True, allow_redirects=False) as response:
                return read_response(response, limit, cancelled, deadline)
        except (RequestException, OSError, ValueError) as error:
            self.logger.debug('Could not read snapd icon for %s (%s)', instance, type(error).__name__)

    def query(self, query: str) -> Optional[List[dict]]:
        if query.strip():
            return self._get('find', list, {'q': query.strip()}, STORE_TIMEOUT)

    def find_by_name(self, name: str) -> Optional[List[dict]]:
        if name:
            return self._get('find', list, {'name': name}, STORE_TIMEOUT, allow_missing=True)

    def available_updates(self) -> Optional[List[dict]]:
        return self._get('find', list, {'select': 'refresh'}, STORE_TIMEOUT)

    def list_all_snaps(self) -> List[dict]:
        rows = self._get('snaps', list)
        self.inventory_failed = rows is None
        return rows or []

    def list_only_apps(self) -> List[dict]:
        return self._get('apps', list) or []

    def list_commands(self, name: str) -> List[dict]:
        return [row for row in self._get('apps', list, {'names': name}) or [] if row.get('snap') == name]

    def change(self, change_id: str) -> Optional[dict]:
        return self._get(f'changes/{change_id}', dict, change_lookup=True)

    def active_changes(self, name: str) -> Optional[List[dict]]:
        return self._get('changes', list, {'select': 'in-progress', 'for': name})

    def cleanup_inventory(self):
        return self._get('snaps', list, {'select': 'all'})

    def cleanup_connections(self):
        return self._get('connections', dict, {'select': 'all'})

    def cleanup_changes(self):
        return self._get('changes', list, {'select': 'in-progress'})

    def mount_directory(self):
        result = self._get('system-info', dict)
        locations = result.get('locations') if result else None
        return locations.get('snap-mount-dir') if isinstance(locations, dict) else None


def is_running() -> bool:
    status = run_cmd('systemctl is-active snapd.service snapd.socket', ignore_return_code=True, print_error=False)
    return bool(status and 'active' in status.splitlines())
