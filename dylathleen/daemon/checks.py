"""Background checks run under a transient DynamicUser, including native recipe evaluation."""
import hashlib
import json
import os
import re
import subprocess
import shutil
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile

import requests

from dylathleen.gems.bin import registry
from dylathleen.gems.bin.client import BinCommand
from dylathleen.gems.debget import catalogue
from dylathleen.gems.debget.privileged import DebGetError, NATIVE, ROOT, atomic_file, package, secure, check_native_paths
from dylathleen.daemon.inventory import STATE, newer, inventory, persist

WORKER = '/usr/lib/dylathleen/check-updates'
GITHUB_TOKEN = Path('/etc/dylathleen/github-token')
RELEASE_CACHE = STATE / 'github-releases.json'
CHECK_TTL = 300


def installed_bin(entries):
    paths = ['/usr/local/bin/bin', '/usr/bin/bin', *(k for k in entries if Path(k).name == 'bin')]
    for key in paths:
        try:
            path = registry.expanded_path(key)
            registry.directory(path.parent, system=True)
            info = registry.regular_file(path, system=True)
            if (info and info.st_mode & 0o005 == 0o005 and
                    all(p.stat().st_mode & 0o001 for p in path.parents)):
                return path
        except (OSError, registry.BinError):
            continue
    return None


def isolated_checks(data, folder):
    properties = ['DynamicUser=yes', 'PrivateDevices=yes', 'PrivateTmp=yes', 'ProtectSystem=strict',
                  'ProtectHome=yes', 'NoNewPrivileges=yes', 'ProtectKernelTunables=yes', 'ProtectControlGroups=yes',
                  'ProtectKernelModules=yes', 'RestrictSUIDSGID=yes', 'RestrictNamespaces=yes',
                  'RestrictAddressFamilies=AF_INET AF_INET6', 'SystemCallFilter=@system-service',
                  'InaccessiblePaths=-/usr/bin/apt -/usr/bin/apt-get -/usr/bin/aptitude -/usr/bin/add-apt-repository '
                  '-/usr/bin/doas -/usr/bin/sudo',
                  'MemoryMax=384M', 'TasksMax=48', 'RuntimeMaxSec=10min', 'LimitFSIZE=32M',
                  'TemporaryFileSystem=/:ro', 'ProtectProc=invisible', 'ProcSubset=pid',
                  'BindReadOnlyPaths=/usr /usr/bin:/bin /usr/lib:/lib -/usr/lib64:/lib64 '
                  '/etc/os-release -/etc/debian_version /etc/resolv.conf /etc/ssl/certs /var/lib/dpkg/status '
                  '-/etc/apt/sources.list -/etc/apt/sources.list.d -/var/lib/apt/lists '
                  f'{folder}/recipes:/etc/deb-get {folder}/cache:/seed',
                  'TemporaryFileSystem=/var/cache/deb-get:rw,mode=1777']
    if data.get('bins'):
        binary = installed_bin(data['bins'])
        if binary:
            # The directory is root-only, and the bind source is always a
            # fixed path without systemd escaping or user-controlled syntax.
            # Bind the validated executable from its own filesystem. /run
            # may be noexec even though the registered binary is executable.
            (folder / 'bin').symlink_to(binary)
            properties.append(f'BindReadOnlyPaths={folder}/bin:/run/dylathleen-bin')
    cmd = ['/usr/bin/systemd-run', '--quiet', '--pipe', '--wait', '--collect', '--service-type=exec',
           *('--property=' + prop for prop in properties), WORKER]
    with TemporaryFile() as output:
        proc = subprocess.run(cmd, input=json.dumps(data).encode(), stdout=output, stderr=subprocess.DEVNULL, timeout=620)
        output.seek(0)
        response = output.read(1024 * 1024 + 1)
    if proc.returncode or len(response) > 1024 * 1024:
        raise OSError('Isolated update check failed')
    return json.loads(response)


def snapshot(data, folder):
    recipes = folder / 'recipes'
    local = recipes / '99-local.d'
    local.mkdir(parents=True)
    cache = folder / 'cache'
    cache.mkdir()
    manifests = {}
    github = {}
    check_native_paths()
    read_errors, unsupported = set(), set()
    sources = catalogue.read_catalogue(read_errors=read_errors)
    installed = data.get('debget', {})
    for name in installed:
        recipe = next((r for r in sources.get(name, ()) if not r.deprecated), None)
        # APT can supply a candidate independently of a deb-get recipe.
        # An unreadable manifest is not evidence that a recipe was withdrawn.
        if (not recipe and installed[name][1] == 'installed' and installed[name][2] not in ('apt', 'ppa')
                and not read_errors.intersection({'*', name})):
            unsupported.add('debget:' + name)
        if recipe and recipe.repo != '00-builtin':
            directory = recipes / (recipe.repo + '.d')
            directory.mkdir(exist_ok=True)
            (directory / name).write_text(recipe.text)
            if recipe.repo != '99-local':
                manifests.setdefault(recipe.repo, []).append(name)
        if recipe and installed[name][1] == 'installed':
            match = re.search(r'^\s*get_github_releases\s+"?([a-zA-Z0-9_-][a-zA-Z0-9_.-]*/[a-zA-Z0-9_-][a-zA-Z0-9_.-]*)"?'
                              r'(?:\s+"?(latest)"?)?\s*$', recipe.text, re.M)
            if match:
                github[name] = (match[1], match[2])
    registry = ROOT / 'installed'
    rows = registry.read_text().splitlines() if secure(registry, missing=True) else []
    selected = [row for row in rows if row.split() and row.split()[0] in installed]
    (recipes / 'installed').write_text(''.join(row + '\n' for row in selected))
    for repo, names in manifests.items():
        (recipes / (repo + '.repo')).write_text('unused\n' + '\n'.join(names) + '\n')
    digest = hashlib.sha256(json.dumps([data.get('bins'), installed, sorted(unsupported), sorted(read_errors)], sort_keys=True).encode())
    for path in sorted(recipes.rglob('*')):
        if path.is_file():
            digest.update(str(path.relative_to(recipes)).encode() + b'\0' + path.read_bytes() + b'\0')
    return digest.hexdigest(), github, unsupported


def release_cache():
    if not secure(RELEASE_CACHE, missing=True):
        return {}
    if RELEASE_CACHE.stat().st_mode & 0o077:
        raise ValueError('Unsafe GitHub cache permissions')
    saved = json.loads(RELEASE_CACHE.read_text())
    if not isinstance(saved, dict):
        raise ValueError('Invalid GitHub cache')
    return {key: record for key, record in saved.items()
            if isinstance(record, list) and len(record) == 2 and type(record[0]) in (int, float)
            and isinstance(record[1], str)}


def seed(cache, projects):
    if not projects:
        return set(), set()
    headers = {}
    if secure(GITHUB_TOKEN, missing=True):
        if GITHUB_TOKEN.stat().st_mode & 0o077:
            raise ValueError('Unsafe GitHub credential permissions')
        token = GITHUB_TOKEN.read_text().strip()
        if not re.fullmatch(r'[a-zA-Z0-9_-]{1,512}', token):
            raise ValueError('Invalid system GitHub credential')
        headers['Authorization'] = 'Bearer ' + token
    try:
        previous = release_cache()
    except (DebGetError, OSError, ValueError):
        previous = {}
    with requests.Session() as session:
        session.trust_env = False
        unavailable, fallback, saved = fetch_releases(session, cache, projects, headers, previous)
    if saved != previous:
        try:
            secure(RELEASE_CACHE, missing=True)
            atomic_file(RELEASE_CACHE, json.dumps(saved), 0o600)
        except (DebGetError, OSError):
            # Failure to persist metadata must not discard this check's seed.
            pass
    return unavailable, fallback


def release_extract(response):
    body = bytearray()
    for block in response.iter_content(65536):
        body.extend(block)
        if len(body) > 4 * 1024 * 1024:
            raise ValueError('Release metadata too large')
    releases = json.loads(body)
    if isinstance(releases, dict):
        releases = [releases]
    urls = (asset['browser_download_url'] for release in releases for asset in release['assets'])
    return ''.join('      "browser_download_url": ' + json.dumps(url) + '\n'
                   for url in urls if '.deb' in url)


def fetch_releases(session, cache, projects, headers, previous):
    groups = {}
    for name, (repo, latest) in projects.items():
        groups.setdefault((repo.lower(), latest or ''), []).append(name)
    unavailable, fallback, saved = set(), set(), {}
    rate_limited = False
    for (repo, latest), names in groups.items():
        endpoint = f'https://api.github.com/repos/{repo}/releases' + ('/latest' if latest else '')
        checked, extract = previous.get(endpoint, (0, ''))
        now = time.time()
        fresh = endpoint in previous and 0 <= now - checked < CHECK_TTL
        if not fresh and not rate_limited:
            try:
                with session.get(endpoint, headers=headers, timeout=(5, 15), stream=True, allow_redirects=False) as response:
                    rate_limited = (response.status_code == 429 or response.headers.get('X-RateLimit-Remaining') == '0'
                                    or response.status_code == 403 and bool(response.headers.get('Retry-After')))
                    if response.status_code != 200:
                        raise ValueError('GitHub release metadata unavailable')
                    extract = release_extract(response)
                checked, fresh = time.time(), True
            except (ValueError, KeyError, TypeError, OSError, requests.RequestException):
                pass
        keys = {'debget:' + name for name in names}
        if fresh or extract:
            saved[endpoint] = [checked, extract]
        if not extract:
            unavailable.update(keys)
            continue
        if not fresh:
            fallback.update(keys)
        for name in names:
            (cache / (name + '.json_extract')).write_text(extract)
            # 0.5.0 requires the selector and filtering mode. 0.4.7 ignores the sidecar.
            (cache / (name + '.json_extract.mode')).write_text(f'{latest}|0\n')
    return unavailable, fallback, saved


def refresh(data):
    keys = {'bin:' + k for k in data.get('bins', {})} | {'debget:' + n for n in data.get('debget', {})}
    with TemporaryDirectory(dir='/run', prefix='dylathleen-check-') as temp:
        folder = Path(temp)
        fingerprint, projects, unsupported = snapshot(data, folder)
        keys -= unsupported
        now = time.time()
        same_fingerprint = data.get('fingerprint') == fingerprint
        if same_fingerprint and 0 <= now - data.get('checked', 0) < CHECK_TTL:
            return
        previous_keys = keys if same_fingerprint else keys - {'debget:' + name for name in projects}
        versions = {k: v for k, v in data.get('updates', {}).items() if k in previous_keys}
        stale = keys.copy()
        try:
            unavailable, fallback = seed(folder / 'cache', projects)
            excluded = unavailable | unsupported
            work = {'bins': data.get('bins', {}), 'debget': {k: v for k, v in data.get('debget', {}).items()
                                                            if 'debget:' + k not in excluded}}
            result = isolated_checks(work, folder) if any(work.values()) else {'updates': {}, 'stale': []}
            if not isinstance(result, dict) or not isinstance(result.get('updates'), dict) or not isinstance(result.get('stale'), list):
                raise ValueError('Malformed worker report')
            unknown = set(result['stale'])
            updates = result['updates']
            if (unknown - keys or updates.keys() - keys or updates.keys() & (unavailable | unknown) or
                    any(not isinstance(v, str) or not re.fullmatch(r'[a-zA-Z0-9.+:~_-]{1,200}', v) for v in updates.values())):
                raise ValueError('Unexpected check result')
            failed = unknown | unavailable
            stale = failed | fallback
            versions = {**{k: v for k, v in versions.items() if k in unknown}, **updates}
        except (ValueError, KeyError, TypeError, OSError, requests.RequestException, subprocess.SubprocessError):
            pass
        current = inventory(data)
        with TemporaryDirectory(dir=temp) as after:
            if snapshot(current, Path(after))[0] != fingerprint:
                current['stale'] = sorted({'bin:' + k for k in current.get('bins', {})} |
                                          {'debget:' + n for n in current.get('debget', {})})
                current.pop('fingerprint', None)
                persist(current)
                return
        data.update(updates=versions, stale=sorted(stale), unsupported=sorted(unsupported),
                    checked=time.time(), fingerprint=fingerprint)
        persist(data)


def main():
    if os.geteuid() == 0:
        raise SystemExit('Background checks require an unprivileged account')
    os.environ.update(HOME='/tmp', PATH='/usr/sbin:/usr/bin:/sbin:/bin', DISABLE_APT='y', LC_ALL='C')
    for item in Path("/seed").iterdir():
        shutil.copyfile(item, Path("/var/cache/deb-get") / item.name)
    data = json.load(sys.stdin)
    versions, stale = {}, []
    for name, (installed, status, method) in data.get('debget', {}).items():
        if status != 'installed':
            continue
        key = 'debget:' + name
        try:
            if method in ('apt', 'ppa'):
                version = catalogue.apt_candidate(name)
            else:
                # deb-get may require "sudo true" before touching its cache.
                # All its cache commands can run as the worker's dynamic UID.
                shim = 'sudo() { "$@"; }; export -f sudo; exec "$@"'
                proc = subprocess.run(['/bin/bash', '-c', shim, 'deb-get', NATIVE, 'show', package(name)],
                                      stdin=subprocess.DEVNULL,
                                      capture_output=True, text=True, timeout=60)
                match = re.search(r'^\s*Published:\s*([^\s]+)\s*$', proc.stdout, re.M)
                if proc.returncode or not match:
                    raise ValueError()
                version = match[1]
            if not version:
                raise ValueError()
            if newer(version, installed):
                versions[key] = version
        except (DebGetError, ValueError, OSError, subprocess.SubprocessError):
            stale.append(key)
    for key, entry in data.get('bins', {}).items():
        if entry.get('pinned'):
            continue
        try:
            with BinCommand('/run/dylathleen-bin', entry) as command:
                update = command.check()
            if update:
                versions['bin:' + key] = update.version
        except Exception:
            stale.append('bin:' + key)
    print(json.dumps({'updates': versions, 'stale': stale}))
