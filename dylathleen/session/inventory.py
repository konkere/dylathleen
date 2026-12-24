"""One short-lived local inventory per change. Keep GI and backend imports out of the owner."""
import json
import logging
import os
import pwd
import re
import subprocess
import sys
from collections import defaultdict
from dataclasses import asdict
from pathlib import Path

from dylathleen.session.identity import Installation, inode, stamp


def key(kind, *parts):
    return json.dumps([1, kind, *parts], separators=(',', ':'))


def split(keys):
    groups = defaultdict(set)
    for raw in keys:
        try:
            version, kind, *fields = json.loads(raw)
            if (version == 1 and all(isinstance(s, str) and s and '\0' not in s for s in (kind, *fields))
                    and raw == key(kind, *fields)):
                groups[kind].add(tuple(fields))
        except (ValueError, TypeError, RecursionError):
            continue
    return groups


def flatpaks(selected, watch):
    import gi
    gi.require_version('Flatpak', '1.0')
    from gi.repository import Flatpak
    from dylathleen.commons.command_launcher import LauncherError
    from dylathleen.gems.flatpak.icons import installation_root
    from dylathleen.gems.flatpak.launchers import FlatpakTarget

    # An absent ref is omitted by libflatpak. Keep its active link watched
    # across an uninstall or the gap between two deployments.
    for fields in selected:
        if len(fields) == 2:
            try:
                target = FlatpakTarget.from_key(fields[0])
                watch(installation_root(target.installation) / 'app' / target.ref / 'active')
            except LauncherError:
                continue
    deployments = []
    for scope in ('user', 'system'):
        root = installation_root(scope)
        watch(root / '.changed')
        if not (root / 'repo').is_dir():
            watch(root / 'repo')
            continue
        installation = (Flatpak.Installation.new_user(None) if scope == 'user'
                        else Flatpak.Installation.new_system(None))
        if not root.samefile(installation.get_path().get_path()):
            raise ValueError('Different Flatpak root')
        for ref in installation.list_installed_refs_by_kind(Flatpak.RefKind.APP, None):
            target = FlatpakTarget(scope, ref.get_name(), ref.get_arch(), ref.get_branch())
            link = root / 'app' / target.ref / 'active'
            watch(link)
            active = link.resolve(strict=True)
            commit = ref.get_commit()
            if (not re.fullmatch('[a-f0-9]{64}', commit) or active.parent != link.parent.resolve()
                    or active != Path(ref.get_deploy_dir()) or active.name.split('.')[0] != commit):
                raise ValueError('Stale Flatpak deployment')
            files = active / 'files'
            if files.is_symlink():
                raise ValueError('Indirect Flatpak deployment')
            # Include unselected installations so a shared mount cannot become unique by filtering.
            deployments.append(Installation('flatpak', key('flatpak', target.key, ref.get_origin()), str(files),
                                            *inode(files), str(link / 'files')))
    wanted = {key('flatpak', *item) for item in selected}
    identities = {(d.device, d.number) for d in deployments if d.key in wanted}
    yield from (d for d in deployments if (d.device, d.number) in identities)


def snaps(selected, watch):
    from dylathleen.gems.snap.snap import SNAP_MOUNTS, INSTANCE, _mount
    from dylathleen.gems.snap.snapd import SnapdClient

    for root in SNAP_MOUNTS:
        watch(root / '*')
    for item in selected:
        if len(item) == 3 and INSTANCE.fullmatch(item[0]):
            for root in SNAP_MOUNTS:
                watch(root / item[0] / 'current')
    client = SnapdClient(logging.getLogger(__name__))
    rows = client.list_all_snaps()
    if client.inventory_failed:
        raise ValueError('Snapd unavailable')
    apps = [row for row in rows if row.get('status') == 'active' and INSTANCE.fullmatch(row['name'])]
    mounts = defaultdict(set)
    for row in apps:
        name = row['name']
        root = _mount(name)
        if root:
            mounts[inode(root / name / 'current')].add(name)
    for row in apps:
        name = row['name']
        identity = ('store', row['id']) if row.get('id') else ('local', row.get('install-date'))
        if (name, *identity) not in selected:
            continue
        mount = _mount(name)
        if not mount:
            continue
        link = mount.resolve() / name / 'current'
        current = link.resolve(strict=True)
        if current.parent != link.parent or current.name != str(row['revision']):
            continue
        parallel = (len(mounts[inode(current)]) > 1 or '_' in name
                    or any(other['name'].startswith(name + '_') for other in apps))
        yield Installation('snap', key('snap', name, *identity), str(current), *inode(current),
                           str(link), name, parallel)


def direct(kind, raw, path):
    if (path.is_absolute() and not path.is_symlink() and path.is_file()
            and path.stat().st_nlink == 1 and os.access(path, os.X_OK)):
        path = path.resolve(strict=True)
        if kind != 'AppImage':
            # Scripts run as their interpreter, which can host unrelated applications.
            with path.open('rb') as stream:
                if stream.read(4) != b'\x7fELF':
                    return
            if re.fullmatch(r'(?:python|perl|ruby|node|java|electron|bash|dash|sh|env)[0-9.]*', path.name):
                return
        yield Installation(kind, raw, str(path), *inode(path))


def bins(selected, watch):
    from dylathleen.daemon.inventory import CACHE, load
    from dylathleen.gems.bin.registry import BinError, check_registered_file, config_path, expanded_path, read_registry
    from dylathleen.gems.bin.releases import Repository

    watch(Path.home() / '.bin/config.json')
    watch(config_path())
    registries = {'user': read_registry(config_path())['bins']}
    watch(CACHE)
    system = any(fields[0] == 'system' for fields in selected if fields)
    if system:
        from dylathleen.daemon.client import refresh
        data, error = refresh(False)
        if error or data.get('errors', {}).get('bin'):
            raise ValueError('System registry unavailable')
    else:
        # Cached system records can veto a user alias, never authorize a target.
        data = load()
    registries['system'] = data.get('bins', {})
    paths = defaultdict(list)
    for scope, registry in registries.items():
        for name, entry in registry.items():
            try:
                path = (expanded_path(name) if scope == 'user' else
                        Path(re.sub(r'^\$(HOME|\{HOME\})/', pwd.getpwuid(0).pw_dir + '/', name)))
                paths[path.resolve()].append((scope, name, entry, path))
                watch(path)
            except (BinError, OSError, RuntimeError):
                continue
    for owners in paths.values():
        if len(owners) != 1:
            continue
        scope, name, entry, original = owners[0]
        try:
            fields = (scope, name, *Repository.parse(entry.get('url'), existing=True))
            if fields in selected and check_registered_file(original, entry, scope == 'system'):
                yield from direct('bin', key('bin', *fields), original)
        except (AttributeError, BinError, OSError, ValueError):
            continue


def images(selected, watch):
    from dylathleen.commons.command_launcher import LauncherError
    from dylathleen.gems.appimage import INSTALLATION_DIR, CONFIG_FILE
    from dylathleen.gems.appimage.config import AppImageConfigManager
    from dylathleen.gems.appimage.launchers import AppImageTarget

    watch(Path(CONFIG_FILE))
    root = AppImageConfigManager().installation_root(INSTALLATION_DIR)
    watch(root)
    watch(root / '*')
    for folder in root.glob('*'):
        if folder.is_dir() and not folder.is_symlink():
            watch(folder / 'data.json')
    for fields in selected:
        if len(fields) == 1:
            try:
                image = AppImageTarget(*fields).executable(root)
                watch(image)
                yield from direct('AppImage', key('AppImage', *fields), image)
            except (LauncherError, OSError, ValueError):
                continue


def debs(selected, watch):
    from dylathleen.gems.debget import catalogue

    watch(catalogue.ROOT / 'installed')
    watch(Path('/var/lib/dpkg/status'))
    names = {fields[0] for fields in selected if len(fields) == 2} & catalogue.registered().keys()
    for name, arch in catalogue.installed_architectures(names).items():
        if (name, arch) not in selected:
            continue
        files = [Path(p) for p in catalogue.installed_files(name)
                 if os.access(p, os.X_OK) and not Path(p).is_symlink() and Path(p).is_file()
                 and not re.search(r'[?*\[\]\\\n]', p)]
        if not files:
            continue
        result = subprocess.run(['/usr/bin/dpkg-query', '-S', '--', *files], capture_output=True,
                                text=True, timeout=10, env=dict(os.environ, LC_ALL='C'))
        if result.returncode:
            continue
        owners = defaultdict(list)
        for line in result.stdout.splitlines():
            owner, _, path = line.partition(': ')
            owners[path].append(owner)
        for path in files:
            if owners[str(path)] in ([name], [name + ':' + arch]) and path.resolve() == path:
                watch(path)
                yield from direct('debget', key('debget', name, arch), path)


LOADERS = {'flatpak': flatpaks, 'snap': snaps, 'bin': bins, 'AppImage': images, 'debget': debs}


def collect(keys):
    entries, paths, errors = [], {}, []

    def watch(path):
        if str(path) not in paths:
            paths[str(path)] = stamp(path)

    for kind, selected in split(keys).items():
        if kind in LOADERS:
            try:
                records = list(LOADERS[kind](selected, watch))
                entries.extend(asdict(entry) for entry in records)
            except Exception:
                # A missing optional backend must not disable unrelated installations.
                errors.append(kind)
    return dict(entries=entries, paths=paths, errors=errors)


if __name__ == '__main__':
    json.dump(collect(json.load(sys.stdin)), sys.stdout)
