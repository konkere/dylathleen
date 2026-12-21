import fcntl
import json
import re
import sqlite3
import time
from abc import ABC, abstractmethod
from contextlib import closing, contextmanager
from dataclasses import astuple, dataclass
from hashlib import sha256
from itertools import chain
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import unquote, urljoin, urlsplit

from dylathleen.gems.appimage.transport import SourceError, bounded_body, https_url, request


def github_repository(value):
    """Canonical owner/repo, allowing a web URL to a specific release."""
    if not isinstance(value, str) or not value:
        return None
    if '://' not in value:
        if value.count('/') != 1:
            return None
        value = 'https://github.com/' + value
    try:
        parts = https_url(value)
    except SourceError:
        return None
    path = parts.path.strip('/').split('/')
    if parts.hostname != 'github.com' or len(path) < 2:
        return None
    if len(path) > 2 and path[2] != 'releases':
        return None
    owner, repo = path[:2]
    repo = repo.removesuffix('.git')
    if (not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9-]{0,38}', owner)
            or not re.fullmatch(r'[a-zA-Z0-9_.-]{1,100}', repo)
            or repo in {'.', '..'} or owner.lower() in {'topics', 'orgs', 'users', 'marketplace'}):
        return None
    return f'{owner.lower()}/{repo.lower()}'


@dataclass(frozen=True)
class CatalogueEntry:
    entry_id: str
    name: str
    description: str
    repository: str | None = None
    page: str | None = None
    icon: str | None = None
    screenshot: str | None = None
    license: str | None = None
    author: str | None = None


@dataclass(frozen=True)
class CatalogueSnapshot:
    entries: tuple[CatalogueEntry, ...]
    revision: str
    etag: str | None = None


class CatalogueAdapter(ABC):
    id: str

    @abstractmethod
    def fetch(self, etag: str | None) -> CatalogueSnapshot | None:
        """Return a validated snapshot or None when the server returned 304."""


def short_text(value, limit=512):
    if isinstance(value, str):
        return ' '.join(value.split())[:limit]


def optional_url(value):
    try:
        https_url(value)
        return value
    except SourceError:
        return None


class AppImageHub(CatalogueAdapter):
    id = 'appimagehub'
    url = 'https://appimage.github.io/feed.json'

    def fetch(self, etag):
        headers = {'If-None-Match': etag} if etag else {}
        with request(self.url, headers=headers, hosts={'appimage.github.io'}) as response:
            if response.status_code == 304:
                return None
            if response.status_code != 200:
                raise SourceError(f'AppImageHub returned HTTP {response.status_code}')
            content = bounded_body(response, 12 * 1024 * 1024)
            return self.parse(content, response.headers.get('ETag'))

    @classmethod
    def parse(cls, content, etag):
        try:
            feed = json.loads(content)
            if not isinstance(feed, dict) or feed.get('version') != 1:
                raise ValueError('Unsupported feed version')
            items = feed['items']
            if not isinstance(items, list) or not 0 < len(items) <= 30000:
                raise ValueError('Invalid number of entries')
            entries = {}
            for item in items:
                entry = cls._entry(item)
                entries.setdefault(entry.entry_id, entry)
        except (ValueError, KeyError, TypeError, UnicodeError) as error:
            raise SourceError('Invalid AppImageHub snapshot') from error
        return CatalogueSnapshot(tuple(entries.values()), sha256(content).hexdigest(), etag)

    @classmethod
    def _entry(cls, item):
        if not isinstance(item, dict) or not (name := short_text(item.get('name'), 256)):
            raise ValueError('Missing catalogue entry name')
        download, links = [], []
        for link in item.get('links') or ():
            if isinstance(link, dict):
                if link.get('type') == 'Download':
                    download.append(link.get('url'))
                elif link.get('type') in ('GitHub', 'GitLab', 'Codeberg'):
                    links.append(link.get('url'))
        declared = {ref for url in links if (ref := github_repository(url))}
        download_refs = {ref for url in download if (ref := github_repository(url))}
        refs = declared | download_refs
        repository = next(iter(refs)) if len(refs) == 1 else None
        page = next((url for url in chain(download, links) if optional_url(url)), None)
        if not page and repository:
            page = 'https://github.com/' + repository
        identity = [name.casefold(), repository] if repository else [name.casefold(), sorted(refs), page]
        entry_id = sha256(json.dumps(identity).encode()).hexdigest()
        authors = item.get('authors')
        author = next((v for a in authors if isinstance(a, dict) and (v := short_text(a.get('name')))), None) \
            if isinstance(authors, list) else None
        return CatalogueEntry(entry_id, name, short_text(item.get('description'), 8192) or '',
                              repository, page, cls._media(item.get('icons'), icon=True), cls._media(item.get('screenshots')),
                              short_text(item.get('license')), author)

    @classmethod
    def _media(cls, links, *, icon=False):
        if isinstance(links, list):
            for value in links:
                if not isinstance(value, str):
                    continue
                try:
                    url = cls._icon_url(value) if icon else urljoin(cls.url, value)
                    if https_url(url).hostname == 'appimage.github.io':
                        return url
                except (ValueError, SourceError):
                    continue

    @classmethod
    def _icon_url(cls, value):
        # Feed paths are relative to database/, unlike absolute media references.
        # A few directory names include a colon (fre:ac) or literal spaces.
        if any(ord(c) < 32 for c in value):
            raise SourceError('Invalid AppImageHub icon URL')
        if re.match(r'^[^/]+/icons/', value):
            value = './' + value
        value = value.replace(' ', '%20')
        parts = urlsplit(value)
        path = unquote(parts.path)
        if not path or '..' in path.split('/') or '\\' in path or (parts.scheme and not parts.netloc):
            raise SourceError('Invalid AppImageHub icon path')
        base = cls.url if parts.path.removeprefix('./').startswith('database/') else urljoin(cls.url, 'database/')
        return urljoin(base, value)


# A feed ETag describes the input bytes, not the way we indexed them.
_PARSER_VERSION = 1
_SCHEMA = '''
CREATE TABLE IF NOT EXISTS snapshots (
    adapter TEXT PRIMARY KEY, revision TEXT NOT NULL, etag TEXT, checked REAL NOT NULL,
    received REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS snapshot_parsers (
    adapter TEXT PRIMARY KEY, revision TEXT NOT NULL, received REAL NOT NULL, parser_version INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS entries (
    adapter TEXT NOT NULL, entry_id TEXT NOT NULL, name TEXT NOT NULL, description TEXT NOT NULL,
    repository TEXT, page TEXT, icon TEXT, screenshot TEXT, license TEXT, author TEXT,
    search_text TEXT NOT NULL, PRIMARY KEY (adapter, entry_id)
);
'''


class CatalogueIndex:
    def __init__(self, path):
        self.path = Path(path)

    @contextmanager
    def _reader(self):
        with closing(sqlite3.connect(self.path.absolute().as_uri() + '?mode=ro', uri=True)) as db:
            yield db

    def snapshot_info(self, adapter_id, *, current_parser=False):
        query = 'SELECT revision, etag, checked, received FROM snapshots'
        if current_parser:
            # Older clients write all five snapshot columns positionally. Keep the
            # marker separate and invalidate it when they replace a snapshot.
            query += ' JOIN snapshot_parsers USING (adapter, revision, received) WHERE adapter=? AND parser_version=?'
            params = (adapter_id, _PARSER_VERSION)
        else:
            query += ' WHERE adapter=?'
            params = (adapter_id,)
        try:
            with self._reader() as db:
                return db.execute(query, params).fetchone()
        except sqlite3.Error:
            return None

    def search(self, words, limit=-1):
        word = words.casefold().strip()
        if not word or limit == 0:
            return ()
        try:
            with self._reader() as db:
                rows = db.execute('''
                    SELECT entry_id, name, description, repository, page, icon, screenshot, license, author
                    FROM entries WHERE instr(search_text, ?) > 0 ORDER BY name COLLATE NOCASE, adapter, entry_id
                ''', (word,))
                results = []
                identities = set()
                for row in rows:
                    entry = CatalogueEntry(*row)
                    if entry.repository:
                        identity = (entry.name.casefold(), entry.repository)
                        if identity in identities:
                            continue
                        identities.add(identity)
                    results.append(entry)
                    if len(results) == limit:
                        break
        except sqlite3.Error:
            return ()
        return tuple(results)

    def refresh(self, adapter, max_age, *, force=False):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.with_suffix('.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            healthy = self._healthy()
            previous = self.snapshot_info(adapter.id, current_parser=True) if healthy else None
            if previous and not force and time.time() - previous[2] < max_age:
                return False
            snapshot = adapter.fetch(previous[1] if previous else None)
            now = time.time()
            if snapshot is None:
                if not previous:
                    raise SourceError('Received 304 without a local catalogue')
                with closing(sqlite3.connect(self.path)) as db, db:
                    db.execute('UPDATE snapshots SET checked=? WHERE adapter=?', (now, adapter.id))
                return False
            if not snapshot.entries:
                raise SourceError('The catalogue snapshot is empty')
            self._publish(adapter.id, snapshot, now, healthy)
            return True

    def _publish(self, adapter_id, snapshot, now, healthy):
        # Only a complete, committed SQLite file is published. Readers holding the old
        # file keep a consistent snapshot, including when the old file is corrupt.
        with TemporaryDirectory(dir=self.path.parent) as directory:
            staged = Path(directory) / self.path.name
            with closing(sqlite3.connect(staged)) as db:
                if healthy:
                    with self._reader() as last_good:
                        last_good.backup(db)
                self._write_snapshot(db, adapter_id, snapshot, now)
            staged.replace(self.path)

    def _healthy(self):
        try:
            with self._reader() as db:
                return db.execute('PRAGMA quick_check').fetchone() == ('ok',)
        except sqlite3.DatabaseError:
            return False

    @staticmethod
    def _write_snapshot(db, adapter_id, snapshot, now):
        db.executescript(_SCHEMA)
        with db:
            db.execute('DELETE FROM entries WHERE adapter=?', (adapter_id,))
            db.executemany('INSERT INTO entries VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                           ((adapter_id, *astuple(entry),
                             '\n'.join(filter(None, (entry.name, entry.description, entry.repository))).casefold())
                            for entry in snapshot.entries))
            db.execute('INSERT OR REPLACE INTO snapshots VALUES (?, ?, ?, ?, ?)',
                       (adapter_id, snapshot.revision, snapshot.etag, now, now))
            db.execute('INSERT OR REPLACE INTO snapshot_parsers VALUES (?, ?, ?, ?)',
                       (adapter_id, snapshot.revision, now, _PARSER_VERSION))
