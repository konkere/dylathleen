"""Optional public project summaries, independent of the bin registry and release checks."""
import json
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from threading import Event, Lock
from time import monotonic, time
from urllib.parse import quote, unquote, urlsplit

import requests

from dylathleen.commons.icons import read_response
from dylathleen.gems.bin.registry import BinError, write_json
from dylathleen.gems.bin.releases import Repository


def project_source(entry):
    source = entry.get('url')
    if not isinstance(source, str):
        return
    try:
        host, owner, name = Repository.parse(source, existing=True)
        url = urlsplit(source if '://' in source else 'https://' + source)
    except (BinError, ValueError):
        return
    if url.query or url.fragment:
        return
    # Accept only repository roots and the release URLs used by bin. Never
    # interpret the first two components of a longer project path as a project.
    suffix = [unquote(part) for part in url.path.strip('/').split('/')[2:]]
    version = entry.get('version')
    release = ['-', 'releases', version] if host == 'gitlab.com' else ['releases', 'tag', version]
    if suffix and suffix != release:
        return
    return host, f'{owner}/{name}'


def project_api(host, project):
    if host == 'github.com':
        return f'https://api.github.com/repos/{project}'
    if host == 'gitlab.com':
        return 'https://gitlab.com/api/v4/projects/' + quote(project, safe='')
    return f'https://codeberg.org/api/v1/repos/{project}'


class Descriptions:
    # Summaries rarely change with releases. Recheck missing ones sooner,
    # and keep the last known text during temporary failures.
    POSITIVE = 7 * 86400
    EMPTY = 86400
    RETRY = 900

    def __init__(self, directory):
        self.directory = directory
        self.pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix='bin-description')
        self.lock = Lock()
        self.pending = {}

    def _read(self, path):
        try:
            data = json.loads(path.read_bytes())
            if isinstance(data, dict):
                return data
        except (OSError, ValueError):
            pass
        return {}

    def _save(self, path, data):
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            write_json(path, data)
        except OSError:
            pass

    def _paused(self, host):
        until = self._read(self.directory / (host + '.limit')).get('until')
        return isinstance(until, (float, int)) and time() < until

    def fill(self, apps, online):
        for app in apps:
            app.use_desktop_description()
            if app.description:
                continue
            source = project_source(app.entry)
            if not source:
                continue
            key = sha256('/'.join(source).encode()).hexdigest()
            path = self.directory / (key + '.json')
            with self.lock:
                record = self._read(path)
                text = record.get('description')
                if isinstance(text, str):
                    app.description = text
                until = record.get('until')
                if not online or (isinstance(until, (float, int)) and time() < until) or self._paused(source[0]):
                    continue
                app.description_pending = True
                if source in self.pending:
                    self.pending[source].append(app)
                else:
                    self.pending[source] = [app]
                    self.pool.submit(self._load, source, path, app.description)

    def _load(self, source, path, previous):
        text, ttl = previous, None
        try:
            if self._paused(source[0]):
                return
            ttl = self.RETRY
            text = self._fetch(*source)
            ttl = self.POSITIVE if text else self.EMPTY
        except (requests.RequestException, OSError, ValueError, TypeError):
            pass
        finally:
            if ttl:
                self._save(path, {'description': text, 'until': time() + ttl})
            with self.lock:
                for app in self.pending.pop(source):
                    app.description = text
                    app.description_pending = False

    def _fetch(self, host, project):
        with requests.Session() as session:
            session.trust_env = False
            with session.get(project_api(host, project), stream=True, allow_redirects=False,
                             timeout=(3, 5)) as response:
                if response.status_code == 429 or (response.status_code == 403 and
                        (response.headers.get('X-RateLimit-Remaining') == '0' or 'Retry-After' in response.headers)):
                    now = time()
                    try:
                        until = max(now + int(response.headers.get('Retry-After', 0)),
                                    int(response.headers.get('X-RateLimit-Reset', 0)))
                    except ValueError:
                        until = now
                    self._save(self.directory / (host + '.limit'), {'until': max(now + self.RETRY, until)})
                    raise ValueError('Rate limited')
                body = read_response(response, 256 * 1024, Event(), monotonic() + 8)
                if not body:
                    raise ValueError('Project metadata unavailable')
                data = json.loads(body)
        field = 'path_with_namespace' if host == 'gitlab.com' else 'full_name'
        if (not isinstance(data, dict) or not isinstance(data.get(field), str)
                or data[field].casefold() != project.casefold() or 'description' not in data):
            raise ValueError('Unexpected project metadata')
        value = data['description']
        if value is not None and not isinstance(value, str):
            raise ValueError('Invalid project description')
        return ' '.join((value or '').split())[:2048]
