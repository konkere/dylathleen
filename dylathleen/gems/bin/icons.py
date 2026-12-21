"""Find an icon explicitly associated with a bin release executable."""
import configparser
import hashlib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from tempfile import NamedTemporaryFile
from time import monotonic, time
from urllib.parse import quote, unquote, urlsplit

import requests

from dylathleen.api.paths import CACHE_DIR
from dylathleen.commons.icons import read_response
from dylathleen.gems.bin.registry import BinError
from dylathleen.gems.bin.releases import Repository

DESKTOP_LIMIT = 256 * 1024
SAFE_NAME = re.compile(r'[a-zA-Z0-9_][a-zA-Z0-9_.+-]{0,254}')
SIZES = ('scalable', '256x256', '128x128', '512x512', '96x96', '64x64', '48x48', '32x32', '24x24', '16x16')


def safe_path(name):
    return (isinstance(name, str) and 0 < len(name) <= 1024
            and all(SAFE_NAME.fullmatch(part) for part in name.split('/')))


def desktop_name(content, binary):
    parser = configparser.ConfigParser(interpolation=None, delimiters=('=',))
    parser.optionxform = str
    try:
        parser.read_string(content.decode('utf-8'))
        entry = parser['Desktop Entry']
        if (entry.get('Type') == 'Application' and entry.get('Hidden') != 'true'
                and entry.get('NoDisplay') != 'true' and entry['Exec'].split()[0] in
                (binary, '/usr/bin/' + binary, '/usr/local/bin/' + binary)
                and SAFE_NAME.fullmatch(entry['Icon'])):
            return entry['Icon']
    except (UnicodeError, configparser.Error, KeyError, IndexError):
        return None


def icon_path(paths, binary, read, *, repository=False):
    """Match one desktop file and one icon family. Never guess from a README."""
    desktops = [p for p in paths if PurePosixPath(p).name == binary + '.desktop']
    if len(desktops) != 1:
        return
    desktop, = desktops
    name = desktop_name(read(desktop, DESKTOP_LIMIT), binary)
    if not name:
        return
    matches = {}
    for path in paths:
        file = PurePosixPath(path)
        if file.suffix not in ('.svg', '.png') or name not in (file.stem, file.name):
            continue
        parent = file.parent
        if parent.name == 'apps' and parent.parent.name in SIZES and parent.parents[1].name in ('icons', 'hicolor'):
            family = parent.parents[1]
            rank = SIZES.index(parent.parent.name)
        elif parent == PurePosixPath(desktop).parent or parent.name in ('icons', 'assets', 'resources', 'pixmaps'):
            family, rank = parent, 0
        else:
            continue
        matches.setdefault(family, []).append((rank, file.suffix != '.svg', path))
    if len(matches) == 1:
        return min(next(iter(matches.values())))[2]
    if not matches and repository and 'tools/cross-compile.sh' in paths:
        # Some projects rename the installed icon when staging a tarball.
        # Accept only literal sibling copy rules, never interpret shell input.
        script = read('tools/cross-compile.sh', DESKTOP_LIMIT).decode('utf-8')
        dest = re.escape(binary) + r'-\$VERSION'
        pair = (rf'^cp {re.escape(desktop)} {dest}\n'
                rf'cp (assets/[\w.+-]+\.(?:png|svg)) {dest}/{re.escape(name)}\.(?:png|svg)$')
        sources = re.findall(pair, script, re.M)
        if len(sources) == 1 and sources[0] in paths:
            return sources[0]


def _artwork_path(path):
    # Some projects keep README logos in .github/assets. Never widen automatic tree matching.
    return safe_path(path.removeprefix('.github/assets/'))


def _manual_paths(paths, release, read):
    """Only explicit user selection may promote a logo to an application icon."""
    names = {release.binary.casefold(), release.project.split('/')[-1].casefold()}
    for path in sorted(p for p in paths if PurePosixPath(p).name == release.binary + '.desktop')[:3]:
        name = desktop_name(read(path, DESKTOP_LIMIT), release.binary)
        if name:
            names.add(name.removesuffix('.png').removesuffix('.svg').casefold())
    matches = []
    for path in paths:
        file = PurePosixPath(path)
        if file.suffix.lower() not in ('.png', '.svg') or not _artwork_path(path):
            continue
        stem = file.stem.casefold()
        tokens = set(re.split('[-_.]', stem))
        # A generic icon in a sibling component need not represent the installed command.
        assets = file.parent.name in ('', 'images', 'img', 'icons', 'assets', 'branding', 'resources', 'pixmaps')
        if stem in names or (tokens & {'logo', 'icon'} and (assets or tokens & names)):
            matches.append((stem not in names, 'logo' not in stem, len(file.parts), path))
    return [match[-1] for match in sorted(matches)]


@dataclass(frozen=True)
class ReleaseIcon:
    host: str
    project: str
    tag: str
    binary: str
    path: Path

    @classmethod
    def for_entry(cls, scope, key, entry):
        source, version = entry.get('url'), entry.get('version')
        if not isinstance(source, str) or not isinstance(version, str) or not SAFE_NAME.fullmatch(version):
            return
        try:
            host, owner, project = Repository.parse(source, existing=True)
        except (BinError, ValueError):
            return
        parsed = urlsplit(source if '://' in source else 'https://' + source)
        suffix = unquote(parsed.path.strip('/')).split('/')[2:]
        if suffix and suffix not in (['releases', 'tag', version], ['-', 'releases', version], ['releases', version]):
            return
        member = entry.get('package_path')
        if member and (not isinstance(member, str) or not safe_path(member)):
            return
        binary = PurePosixPath(member or key).name
        if not SAFE_NAME.fullmatch(binary):
            return
        identity = (scope, key, source, version, entry.get('selected_asset'), member, entry.get('hash'))
        digest = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
        return cls(host, f'{owner}/{project}', version, binary, Path(CACHE_DIR) / 'bin/icons' / digest)

    def store(self, content):
        """Publish a complete file without following or replacing an existing entry."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=self.path.parent) as tmp:
            tmp.write(content)
            tmp.flush()
            os.link(tmp.name, self.path)

    def download(self, limit, cancelled):
        miss, error = self.path.with_suffix('.missing'), self.path.with_suffix('.error')
        for marker, ttl in ((miss, 86400), (error, 900)):
            try:
                if 0 <= time() - marker.lstat().st_mtime < ttl:
                    return
            except FileNotFoundError:
                pass
        try:
            with requests.Session() as session:
                session.trust_env = False
                api = IconRepository(self, session, limit, cancelled)
                paths = api.tree()
                path = icon_path(paths, self.binary, api.read, repository=True)
                if path:
                    return api.read(path, limit)
            marker = miss
        except (requests.RequestException, ValueError, KeyError, TypeError, OSError):
            marker = error
        if not cancelled.is_set():
            self._mark(marker)

    def invalid_image(self):
        self._mark(self.path.with_suffix('.error'))

    def alternatives(self, limit, cancelled):
        """Bounded, anonymous reads of this tag only. Leave the automatic cache untouched."""
        with requests.Session() as session:
            session.trust_env = False
            api = IconRepository(self, session, limit, cancelled)
            try:
                paths = api.tree()
            except ValueError:
                # Large trees can exceed the response limit. Only follow relative image
                # references in the tagged README, never arbitrary links or branch URLs.
                if cancelled.is_set():
                    return
                body = api.read('README.md', DESKTOP_LIMIT).decode('utf-8')
                pattern = r'''(?:!\[[^\]]*\]\(|src(?:set)?=["'])(?:\./)?([\w./+-]+\.(?:png|svg))(?=["')\s])'''
                paths = {v for v in re.findall(pattern, body, re.I) if _artwork_path(v)}
            remaining = limit
            for path in _manual_paths(paths, self, api.read)[:6]:
                if cancelled.is_set() or remaining <= 0 or monotonic() >= api.deadline:
                    return
                try:
                    content = api.read(path, remaining, artwork=True)
                except (ValueError, requests.RequestException):
                    continue
                remaining -= len(content)
                yield f'{self.host}/{self.project}@{self.tag}/{path}', content

    @staticmethod
    def _mark(marker):
        marker.parent.mkdir(parents=True, exist_ok=True)
        try:
            marker.touch(mode=0o600, exist_ok=False)
        except FileExistsError:
            os.utime(marker, follow_symlinks=False)


class IconRepository:
    """Anonymous, bounded reads of public releases, independent of installer credentials."""
    def __init__(self, release, session, limit, cancelled):
        self.release = release
        self.session = session
        self.limit = limit
        self.cancelled = cancelled
        self.deadline = monotonic() + 15
        self.gitlab = release.host == 'gitlab.com'
        self.github = release.host == 'github.com'
        if self.gitlab:
            self.api = f'https://gitlab.com/api/v4/projects/{quote(release.project, safe="")}/repository'
        elif self.github:
            self.api = f'https://api.github.com/repos/{release.project}'
        else:
            self.api = f'https://codeberg.org/api/v1/repos/{release.project}'

    def _get(self, url, limit, params=None):
        if self.cancelled.is_set() or monotonic() >= self.deadline:
            raise TimeoutError()
        with self.session.get(url, params=params, timeout=(3, 5), stream=True, allow_redirects=False) as response:
            data = read_response(response, limit, self.cancelled, self.deadline)
            if not data:
                raise ValueError('Unavailable or oversized repository response')
            return data, response.headers.get('X-Next-Page')

    def tree(self):
        tag = self.release.tag
        paths = set()
        remaining = self.limit
        for page in range(1, 4):
            if self.gitlab:
                url = self.api + '/tree'
                params = dict(ref=tag, recursive='true', page=page, per_page=100)
            elif self.github:
                url = self.api + '/git/trees/' + quote('refs/tags/' + tag, safe='')
                params = dict(recursive=1)
            else:
                url = self.api + '/git/trees/' + quote(tag, safe='')
                params = dict(recursive='true', page=page, per_page=100)
            body, more = self._get(url, remaining, params)
            remaining -= len(body)
            data = json.loads(body)
            rows = data if self.gitlab else data['tree']
            for row in rows:
                if (row['type'] == 'blob' and row['mode'] in ('100644', '100755')
                        and safe_path(row['path'])):
                    paths.add(row['path'])
            if self.gitlab:
                if more == '' or (more is None and len(rows) < 100):
                    return paths
            elif not data['truncated']:
                return paths
            elif self.github:
                break
        raise ValueError('Incomplete repository tree')

    def read(self, path, limit, *, artwork=False):
        if not (_artwork_path(path) if artwork else safe_path(path)):
            raise ValueError('Invalid repository path')
        tag = self.release.tag
        if self.github:
            url = f'https://raw.githubusercontent.com/{self.release.project}/refs/tags/{quote(tag)}/{quote(path)}'
            return self._get(url, limit)[0]
        if self.gitlab:
            url = f'{self.api}/files/{quote(path, safe="")}/raw'
        else:
            url = f'{self.api}/raw/{quote(path)}'
        return self._get(url, limit, dict(ref=tag))[0]
