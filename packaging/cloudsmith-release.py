#!/usr/bin/env python3
"""Fetch an existing GitHub release DEB or publish it to Cloudsmith."""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


REPOSITORY = 'konkere/dylathleen'
ASSET_ROOT = f'https://github.com/{REPOSITORY}/releases/download/'
CLOUDSMITH_API = f'https://api.cloudsmith.io/v1/packages/{REPOSITORY}/'
CLOUDSMITH_CDN = f'https://dl.cloudsmith.io/public/{REPOSITORY}/deb/'
DISTRIBUTION = 'any-distro/any-version'
LICENSE = {'spdx_license': 'Zlib', 'license_url': f'https://github.com/{REPOSITORY}/blob/main/LICENSE'}


def api_json(url, credential_header=None, credential=None):
    request = Request(url, headers={'Accept': 'application/json', 'User-Agent': 'dylathleen-release'})
    if credential:
        request.add_unredirected_header(credential_header, credential)
    with urlopen(request, timeout=30) as response:
        return json.load(response)


def download(url, destination):
    subprocess.run(['curl', '--fail', '--silent', '--show-error', '--location',
                    '--proto', '=https', '--proto-redir', '=https', '--retry', '4',
                    '--max-time', '90', '--output', destination, url], check=True)


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def deb_field(path, field):
    return subprocess.check_output(['dpkg-deb', '-f', path, field], text=True).strip()


def fetch_release(tag, directory):
    if not re.fullmatch(r'v[0-9]+(?:\.[0-9]+){2,}', tag):
        raise ValueError('Specify a stable release tag, for example v0.7.4')
    release = api_json(f'https://api.github.com/repos/{REPOSITORY}/releases/tags/{tag}',
                       'Authorization', f'Bearer {os.environ["GH_TOKEN"]}' if os.getenv('GH_TOKEN') else None)
    if (release['tag_name'] != tag or release['draft'] or release['prerelease']
            or not release['published_at']):
        raise ValueError(f'{tag} is not a published stable release')

    version_prefix = tag[1:] + '-'
    assets = [asset for asset in release['assets']
              if re.fullmatch(rf'dylathleen_{re.escape(version_prefix)}[0-9.]+_all\.deb', asset['name'])]
    if len(assets) != 1:
        raise ValueError(f'{tag} must contain exactly one Dylath-Leen Architecture: all DEB')
    asset, = assets
    expected = asset.get('digest') or ''
    if asset['state'] != 'uploaded' or not re.fullmatch(r'sha256:[a-f0-9]{64}', expected):
        raise ValueError(f'{tag} has no uploaded DEB with a GitHub SHA-256 digest')

    directory.mkdir(parents=True, exist_ok=True)
    path = directory / asset['name']
    url = f'{ASSET_ROOT}{tag}/{path.name}'
    download(url, path)
    if f'sha256:{sha256(path)}' != expected:
        raise ValueError(f'SHA-256 mismatch for {path.name}')
    version = deb_field(path, 'Version')
    if (deb_field(path, 'Package') != 'dylathleen' or deb_field(path, 'Architecture') != 'all'
            or path.name != f'dylathleen_{version}_all.deb'):
        raise ValueError(f'Unexpected package metadata in {path.name}')
    print(f'Verified {tag} {path.name} {expected}', file=sys.stderr)
    return path


def find_package(version, path, key):
    # Check every distribution for the version to catch a prior, differently targeted upload.
    matches = []
    for page in range(1, 1001):
        query = urlencode({'query': 'format:deb name:dylathleen', 'page': page, 'page_size': 100})
        packages = api_json(f'{CLOUDSMITH_API}?{query}', 'X-Api-Key', key)
        if not isinstance(packages, list):
            raise ValueError('Unexpected Cloudsmith package list response')
        matches.extend(package for package in packages
                       if package['name'] == 'dylathleen' and package['format'] == 'deb'
                       and (version in (package['version'], package.get('version_orig'))
                            or package['filename'] == path.name))
        if len(packages) < 100:
            break
    else:
        raise ValueError('Cloudsmith package list did not finish paginating')
    if len(matches) > 1:
        raise ValueError(f'Cloudsmith already contains multiple entries for {version}')
    return matches[0] if matches else None


def check_package(package, path, digest, version):
    if (package['name'] != 'dylathleen' or package['format'] != 'deb'
            or version not in (package['version'], package.get('version_orig'))
            or package['filename'] != path.name or package['checksum_sha256'] != digest):
        raise ValueError(f'Cloudsmith already contains conflicting content for {path.name}')
    distro = (package.get('distro') or {}).get('slug')
    suite = (package.get('distro_version') or {}).get('slug')
    if f'{distro}/{suite}' != DISTRIBUTION or [arch['name'] for arch in package['architectures']] != ['all']:
        raise ValueError(f'Cloudsmith already contains {path.name} for another distribution or architecture')
    if package['is_sync_failed'] or package['is_quarantined']:
        raise ValueError(f'Cloudsmith could not synchronize {path.name}; inspect its package status')


def ready(package):
    return package['is_sync_completed'] and package['indexed'] and package['is_downloadable']


def verify_download(package, path, digest):
    url = package['cdn_url']
    if not url.startswith(CLOUDSMITH_CDN):
        raise ValueError('Unexpected Cloudsmith public download URL')
    with TemporaryDirectory() as directory:
        fetched = Path(directory) / path.name
        download(url, fetched)
        if sha256(fetched) != digest or fetched.read_bytes() != path.read_bytes():
            raise ValueError(f'Cloudsmith download differs from {path.name}')
    print(f'Cloudsmith download matches {path.name} byte for byte ({digest})')


def ensure_license(package, path, digest, version, key):
    identifier = package['slug_perm']
    if not isinstance(identifier, str) or not re.fullmatch(r'[-A-Za-z0-9_]+', identifier):
        raise ValueError('Invalid Cloudsmith package identifier')
    url = f'{CLOUDSMITH_API}{identifier}/'

    def read_package():
        current = api_json(url, 'X-Api-Key', key)
        check_package(current, path, digest, version)
        if current['slug_perm'] != identifier or current['cdn_url'] != package['cdn_url'] or not ready(current):
            raise ValueError('Cloudsmith package identity or availability changed')
        return current

    current = read_package()
    if all(current.get(field) == value for field, value in LICENSE.items()):
        print('Cloudsmith license and URL already match')
        return

    # Package responses may omit license_url. Reapplying the same two fields also
    # repairs a missing link after an interrupted run, without republishing the DEB.
    request = Request(url + 'update-license/', data=json.dumps(LICENSE).encode(), method='PATCH',
                      headers={'Content-Type': 'application/json', 'Accept': 'application/json'})
    request.add_unredirected_header('X-Api-Key', key)
    try:
        with urlopen(request, timeout=30):
            pass
    except HTTPError as error:
        raise ValueError(f'Cloudsmith license update failed (HTTP {error.code}). '
                         'Check package permissions and retry the same release.') from error

    current = read_package()
    verify_download(current, path, digest)
    if current.get('spdx_license') != LICENSE['spdx_license']:
        raise ValueError('Cloudsmith did not confirm the Zlib SPDX license')
    if 'license_url' not in current:
        print('::warning::Cloudsmith confirmed Zlib but omitted license_url. Check the link in Compliance.')
    elif current['license_url'] != LICENSE['license_url']:
        raise ValueError('Cloudsmith did not confirm the license URL')
    else:
        print('Cloudsmith confirmed Zlib and the license URL')


def publish(path, expected_digest):
    digest = sha256(path)
    if digest != expected_digest:
        raise ValueError(f'SHA-256 mismatch before publishing {path.name}')
    key = os.environ.get('CLOUDSMITH_API_KEY')
    if not key:
        raise ValueError('CLOUDSMITH_API_KEY is required for publishing')
    version = deb_field(path, 'Version')
    if path.name != f'dylathleen_{version}_all.deb':
        raise ValueError('Unexpected DEB filename')
    read_only = version.startswith('0.7.4-')
    package = find_package(version, path, key)
    if package is None:
        if read_only:
            raise ValueError('Cloudsmith publication of 0.7.4 is read-only')
        subprocess.run(['cloudsmith', 'push', 'deb', '--no-republish', '--component', 'main',
                        f'{REPOSITORY}/{DISTRIBUTION}', path], check=True)
    else:
        check_package(package, path, digest, version)
        print(f'{path.name} is already in Cloudsmith with the same SHA-256; skipping upload')

    deadline = time.monotonic() + 300
    while time.monotonic() < deadline:
        if package is not None:
            check_package(package, path, digest, version)
            if ready(package):
                verify_download(package, path, digest)
                if not read_only:
                    ensure_license(package, path, digest, version, key)
                return
        time.sleep(5)
        package = find_package(version, path, key)
    raise ValueError(f'{path.name} did not become publicly downloadable in time')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subcommands = parser.add_subparsers(dest='operation', required=True)
    fetch_parser = subcommands.add_parser('fetch')
    fetch_parser.add_argument('tag')
    fetch_parser.add_argument('directory', type=Path)
    publish_parser = subcommands.add_parser('publish')
    publish_parser.add_argument('package', type=Path)
    publish_parser.add_argument('sha256')
    args = parser.parse_args()
    try:
        if args.operation == 'fetch':
            print(fetch_release(args.tag, args.directory))
        else:
            publish(args.package, args.sha256)
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))


if __name__ == '__main__':
    main()
