import fcntl
import json
import os
import re
import time
from abc import ABC, abstractmethod
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from fnmatch import fnmatchcase
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import unquote

from dylathleen.gems.appimage.artifact import check_header
from dylathleen.gems.appimage.catalogue import github_repository
from dylathleen.gems.appimage.transport import SourceError, bounded_body, https_url, request


@dataclass(frozen=True)
class UpdateSource:
    kind: str
    location: str
    channel: str = 'stable'
    asset_glob: str | None = None
    repository_id: int | None = None
    expected_sha256: str | None = None
    keyring: str | None = None
    signature_url: str | None = None

    @classmethod
    def from_dict(cls, data):
        if isinstance(data, dict):
            try:
                source = cls(**data)
            except TypeError:
                return None
            if not all(isinstance(value, str) and value for value in (source.kind, source.location, source.channel)):
                return None
            if source.repository_id is not None and (type(source.repository_id) is not int or source.repository_id <= 0):
                return None
            if any(value is not None and not isinstance(value, str)
                   for value in (source.asset_glob, source.expected_sha256, source.keyring, source.signature_url)):
                return None
            return source

    def to_dict(self):
        return {key: val for key, val in asdict(self).items() if val is not None}


@dataclass(frozen=True)
class Artifact:
    id: str
    name: str
    url: str
    size: int | None = None
    sha256: str | None = None
    signature_url: str | None = None
    etag: str | None = None
    last_modified: str | None = None


@dataclass(frozen=True)
class Release:
    id: str
    tag: str
    published_at: datetime | None
    artifacts: tuple[Artifact, ...]
    prerelease: bool = False


@dataclass(frozen=True)
class ReleaseResult:
    releases: tuple[Release, ...]
    fresh: bool
    repository_id: int | None = None
    problem: str | None = None


class ReleaseResolver(ABC):
    kind: str

    @abstractmethod
    def releases(self, source: UpdateSource, *, online: bool, history: bool = False,
                 force: bool = False) -> ReleaseResult:
        """Return releases for the selected source, retaining cached results on failure."""


class SourceResolvers:
    def __init__(self, resolvers):
        self.by_kind = {resolver.kind: resolver for resolver in resolvers}

    def releases(self, source, **kwargs):
        if source and (resolver := self.by_kind.get(source.kind)):
            return resolver.releases(source, **kwargs)
        return ReleaseResult((), False, problem='source_missing')


def read_json(path):
    try:
        with Path(path).open('rb') as stream:
            return json.load(stream)
    except (OSError, ValueError):
        return None


def write_json(path, data):
    path = Path(path)
    with NamedTemporaryFile(mode='w', dir=path.parent, prefix=f'.{path.name}-', delete=False) as tmp:
        staged = Path(tmp.name)
        try:
            json.dump(data, tmp)
            tmp.flush()
            os.fsync(tmp.fileno())
            os.replace(staged, path)
        finally:
            staged.unlink(missing_ok=True)


def checksum(value):
    if isinstance(value, str) and re.fullmatch(r'[a-fA-F0-9]{64}', value):
        return value.lower()


def github_tag(url):
    try:
        parts = https_url(url)
        if parts.hostname != 'github.com':
            return None
        _, _, releases, download, tag, name = map(unquote, parts.path.strip('/').split('/', 5))
        if releases == 'releases' and download == 'download' and tag and name and '/' not in name:
            return tag, name
    except (ValueError, SourceError):
        return None


def asset_mask(name, tag):
    """Keep the selected build variant, replacing only the version token."""
    for value, marker in ((tag, '{tag}'), (tag.removeprefix('v'), '{version}')):
        if value and re.search(r'\d', value):
            match = re.search(r'(?<![a-z0-9])' + re.escape(value) + r'(?![a-z0-9])', name, re.I)
            if match:
                return _literal_mask(name[:match.start()]) + marker + _literal_mask(name[match.end():])
    return _literal_mask(name)


def _literal_mask(name):
    return ''.join(f'[{char}]' if char in '*?[' else char for char in name)


def architecture_hint(name):
    match = re.search(r'(?<![a-z0-9])(aarch64|arm64|armhf|armv[5-8]l?|riscv64|ppc64le|s390x|i[3-6]86|'
                      r'x86[-_]?64|x86|x64|amd64)(?![a-z0-9])', name.lower())
    if match:
        return 'x86_64' if match[0] in ('x86_64', 'x86-64', 'x8664', 'x64', 'amd64') else 'other'


def matching_assets(release, source):
    mask = source.asset_glob
    if mask:
        mask = mask.replace('{tag}', _literal_mask(release.tag))
        mask = mask.replace('{version}', _literal_mask(release.tag.removeprefix('v')))
    return tuple(asset for asset in release.artifacts
                 if (source.kind != 'github_releases' or architecture_hint(asset.name) != 'other')
                 and (not mask or fnmatchcase(asset.name, mask)))


class GithubReleases(ReleaseResolver):
    kind = 'github_releases'
    api = 'https://api.github.com'
    ttl = 60 * 60
    page_size = 30
    history_pages = 4

    def __init__(self, cache):
        self.cache = Path(cache)

    @contextmanager
    def _locked(self, slug):
        self.cache.mkdir(parents=True, exist_ok=True)
        key = sha256(slug.encode()).hexdigest()
        with (self.cache / f'{key}.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield self.cache / f'{key}.json'

    def releases(self, source, *, online, history=False, force=False):
        slug = github_repository(source.location)
        if not slug or source.channel not in ('stable', 'prerelease'):
            return ReleaseResult((), False, problem='source_invalid')
        try:
            with self._locked(slug) as path:
                original = read_json(path)
                cached = dict(original) if isinstance(original, dict) else {}
                if online:
                    try:
                        result = self._refresh(path, slug, source, cached, history, force)
                        return result
                    except (SourceError, OSError, ValueError, TypeError, KeyError):
                        # Return only the last successful snapshot for this publisher.
                        cached = original if isinstance(original, dict) else {}
                try:
                    return self._result(slug, source, cached, False, history,
                                        'source_unavailable' if online else 'source_offline')
                except (SourceError, ValueError, TypeError, KeyError):
                    return ReleaseResult((), False, problem='source_unavailable')
        except OSError:
            return ReleaseResult((), False, problem='source_unavailable')

    def _refresh(self, path, slug, source, cached, history, force):
        before = cached.copy()
        cached['identity'] = self._api(f'/repos/{slug}', cached.get('identity'), force, dict)
        repo_id = self._publisher(slug, source, cached)
        if repo_id is None:
            raise SourceError('Missing repository identity')
        if cached.get('repository_id') != repo_id:
            cached['pages'] = {}
        cached['repository_id'] = repo_id

        pages = dict(cached.get('pages') or {})
        for page in range(1, (self.history_pages if history else 1) + 1):
            key = str(page)
            # The immutable numeric repository path avoids a slug transfer between API calls.
            record = self._api(f'/repositories/{repo_id}/releases?per_page={self.page_size}&page={page}',
                               pages.get(key), force, list)
            pages[key] = record
            if not record.get('next'):
                pages = {n: value for n, value in pages.items() if int(n) <= page}
                break
        cached['pages'] = pages
        result = self._result(slug, source, cached, True, history)
        if before != cached:
            write_json(path, cached)
        return result

    @staticmethod
    def _publisher(slug, source, cached):
        info = (cached.get('identity') or {}).get('value') or {}
        if not info:
            return None
        repo_id = info.get('id')
        if (not isinstance(repo_id, int) or repo_id <= 0 or str(info.get('full_name', '')).casefold() != slug
                or (source.repository_id is not None and source.repository_id != repo_id)):
            raise SourceError('GitHub repository identity changed')
        return repo_id

    def _result(self, slug, source, cached, fresh, history, problem=None):
        repo_id = self._publisher(slug, source, cached)
        pages = cached.get('pages') or {}
        output = {}
        for page in range(1, (self.history_pages if history else 1) + 1):
            record = pages.get(str(page))
            if not record:
                break
            for item in record['value']:
                release = self._release(slug, item)
                if release and release.prerelease == (source.channel == 'prerelease'):
                    output.setdefault(release.id, release)
            if not record.get('next'):
                break
        ordered = sorted(output.values(), key=lambda r: r.published_at or datetime.min.replace(tzinfo=timezone.utc),
                         reverse=True)
        return ReleaseResult(tuple(ordered), fresh, repo_id, problem)

    def _api(self, path, previous, force, expected_type):
        now = time.time()
        if isinstance(previous, dict) and (not isinstance(previous.get('checked'), (int, float))
                                           or not isinstance(previous.get('value'), expected_type)):
            previous = None
        if previous and not force and now - previous['checked'] < self.ttl:
            return previous
        pause = read_json(self.cache / 'rate-limit.json')
        if isinstance(pause, (int, float)) and pause > now:
            raise SourceError('GitHub API is rate limited')

        headers = {'Accept': 'application/vnd.github+json'}
        token = (os.environ.get('DYLATHLEEN_GITHUB_TOKEN') or os.environ.get('GITHUB_AUTH_TOKEN')
                 or os.environ.get('GITHUB_TOKEN'))
        if token:
            headers['Authorization'] = f'Bearer {token.strip()}'
        if previous and previous.get('etag'):
            headers['If-None-Match'] = previous['etag']
        with request(self.api + path, headers=headers, hosts={'api.github.com'}, redirects=0) as response:
            status = response.status_code
            if status == 304 and previous:
                return {**previous, 'checked': now}
            retry = response.headers.get('Retry-After')
            if status == 429 or (status == 403 and (retry or response.headers.get('X-RateLimit-Remaining') == '0')):
                try:
                    retry_at = now + int(retry) if retry else int(response.headers.get('X-RateLimit-Reset', '0'))
                except ValueError:
                    retry_at = now + 60
                write_json(self.cache / 'rate-limit.json', max(now + 60, retry_at))
            if status != 200:
                raise SourceError(f'GitHub returned HTTP {status}')
            value = json.loads(bounded_body(response, 10 * 1024 * 1024))
            if not isinstance(value, expected_type):
                raise SourceError('Unexpected GitHub API response')
            return {'checked': now, 'etag': response.headers.get('ETag'), 'value': value,
                    'next': 'rel="next"' in response.headers.get('Link', '')}

    @staticmethod
    def _release(slug, item):
        if not isinstance(item, dict):
            raise SourceError('Invalid GitHub release')
        if item.get('draft') is True:
            return None
        tag, pub, release_id = item.get('tag_name'), item.get('published_at'), item.get('id')
        if not isinstance(tag, str) or not tag or not isinstance(release_id, int) or not isinstance(pub, str):
            raise SourceError('Incomplete GitHub release')
        date = datetime.fromisoformat(pub.replace('Z', '+00:00'))
        if date.tzinfo is None:
            raise SourceError('GitHub release has an invalid publication time')
        files = item.get('assets')
        if not isinstance(files, list) or any(not isinstance(asset, dict) for asset in files):
            raise SourceError('Invalid GitHub assets')
        valid = {}
        for data in files:
            name, url = data.get('name'), data.get('browser_download_url')
            if (isinstance(name, str) and github_repository(url) == slug and github_tag(url) == (tag, name)
                    and data.get('state') == 'uploaded'):
                valid[name] = data
        artifacts = []
        for name, data in valid.items():
            asset_id, size = data.get('id'), data.get('size')
            if not name.lower().endswith('.appimage') or not isinstance(asset_id, int) or not isinstance(size, int) or size <= 0:
                continue
            raw = data.get('digest')
            digest = checksum(raw[7:]) if isinstance(raw, str) and raw.startswith('sha256:') else None
            if raw and digest is None:
                raise SourceError('Invalid SHA-256 in GitHub asset metadata')
            signature = valid.get(name + '.asc') or valid.get(name + '.sig') or {}
            artifacts.append(Artifact(str(asset_id), name, data['browser_download_url'], size,
                                      digest, signature.get('browser_download_url')))
        return Release(str(release_id), tag, date, tuple(artifacts), item.get('prerelease') is True)


class HttpsSource(ReleaseResolver):
    kind = 'https'

    def releases(self, source, *, online, history=False, force=False):
        if not online:
            return ReleaseResult((), False, problem='source_offline')
        try:
            parts = https_url(source.location)
            name = unquote(parts.path.rsplit('/', 1)[-1])
            if not name:
                name = 'application.AppImage'
            with request(source.location, headers={'Range': 'bytes=0-63', 'Accept-Encoding': 'identity'}) as response:
                if response.status_code not in (200, 206):
                    raise SourceError(f'Download server returned HTTP {response.status_code}')
                check_header(next(response.iter_content(64), b''))
                if response.status_code == 206:
                    length = response.headers.get('Content-Range', '').rsplit('/', 1)[-1]
                else:
                    length = response.headers.get('Content-Length')
                size = int(length) if length and length.isascii() and length.isdigit() else None
                etag = response.headers.get('ETag')
                if etag and etag.startswith('W/'):
                    etag = None
                modified = response.headers.get('Last-Modified')
                marker = etag or modified
                artifact_id = sha256(marker.encode()).hexdigest() if marker else ''
                asset = Artifact(artifact_id, name, source.location, size, source.expected_sha256,
                                 source.signature_url, etag, modified)
                return ReleaseResult((Release(artifact_id, modified or '', None, (asset,)),), True,
                                     problem=None if marker else 'source_unversioned')
        except (SourceError, OSError, ValueError):
            return ReleaseResult((), False, problem='source_unavailable')
