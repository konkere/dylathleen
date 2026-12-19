"""Read deployment state and the matching remote's update set (Flatpak 1.12+)."""
import configparser
import logging
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from packaging.version import InvalidVersion, Version

from dylathleen.api.abstract.model import UpdateIssue
from dylathleen.commons.installed_files import InstalledFiles


def _read(*args):
    result = subprocess.run(['flatpak', *args], stdin=subprocess.DEVNULL,
                            capture_output=True, text=True, timeout=60,
                            env={**os.environ, 'LC_ALL': 'C.UTF-8', 'LANGUAGE': ''}, check=True)
    return result.stdout


def application_files(scope, ref):
    try:
        path = _read('info', '--' + scope, '--show-location', ref).strip()
    except (OSError, subprocess.SubprocessError) as exc:
        logging.getLogger(__name__).warning('Flatpak location (%s): %s', ref, exc)
        return None
    if not os.path.isabs(path):
        return None

    deployment = Path(path)
    metadata = configparser.ConfigParser(interpolation=None, strict=False)
    launcher = None
    try:
        metadata.read(deployment / 'metadata', encoding='utf-8')
        command = metadata.get('Application', 'command', fallback='')
        if command.startswith('/app/'):
            launcher = deployment / 'files' / command.removeprefix('/app/')
        elif command and '/' not in command:
            launcher = deployment / 'files/bin' / command
    except (OSError, UnicodeError, configparser.Error) as exc:
        logging.getLogger(__name__).warning('Flatpak metadata (%s): %s', ref, exc)
    if not launcher or not launcher.is_file():
        app_id = ref.removeprefix('app/').split('/')[0]
        launcher = deployment / 'export/bin' / app_id
    return InstalledFiles.collect(deployment, launcher)


def _updates(scope, origin):
    return _read('remote-ls', '--' + scope, '--updates', '--all', '--arch=*',
                 '--columns=ref,origin,commit,version', '--', origin)


def catalogue_version(installed, reported):
    # An older catalogue release is insufficient evidence of a downgrade.
    if installed and reported:
        try:
            if Version(reported) < Version(installed):
                return None
        except InvalidVersion:
            pass
    return reported or None


def inventory(scope, online, check_errors=None):
    columns = 'ref,origin,active,version,name,description,runtime,options'
    output = _read('list', '--' + scope, '--all', '--columns=' + columns)
    rows = {}
    for line in output.splitlines():
        parts = line.split('\t')
        # Flatpak 1.12 omits the final column if the deployment has no options.
        if len(parts) == 7:
            parts.append('')
        if len(parts) != 8:
            raise ValueError('Malformed Flatpak inventory')
        ref, origin, commit, version, name, description, required_runtime, options = parts
        runtime = 'runtime' in options.split(',')
        if ref.count('/') == 2:
            ref = ('runtime/' if runtime else 'app/') + ref
        if ref.count('/') != 3:
            raise ValueError('Malformed Flatpak ref')
        kind, app_id, arch, branch = ref.split('/')
        rows[ref, origin] = dict(id=app_id, arch=arch, branch=branch, ref=ref,
                                 runtime=kind == 'runtime', installation=scope, origin=origin,
                                 required_runtime=required_runtime, commit=commit, version=version or None, name=name or app_id,
                                 description=description, partial='partial' in options)
    if online and rows:
        _check_origins(scope, rows, check_errors)
    return list(rows.values())


def _check_origins(scope, rows, check_errors):
    def failed(group, exc):
        for row in group:
            row['update_issue'] = UpdateIssue.ERROR
        if check_errors is not None:
            check_errors.append(scope)
        logging.getLogger(__name__).warning('Flatpak update check (%s): %s', scope, exc)

    try:
        remotes = {}
        for line in _read('remotes', '--' + scope, '--show-disabled', '--columns=name,url,options').splitlines():
            name, url, *options = line.split('\t')
            remotes[name] = (url, options[0].split(',') if options else ())
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        failed(rows.values(), exc)
        return

    # An explicit remote makes remote-ls report failures instead of silently
    # skipping a broken remote alongside other, healthy origins.
    for origin in dict.fromkeys(row['origin'] for row in rows.values()):
        group = [row for row in rows.values() if row['origin'] == origin]
        url, options = remotes.get(origin, ('', ()))
        if not url or 'disabled' in options:
            # flatpak install <bundle> creates a non-enumerable origin without a URL.
            issue = UpdateIssue.DISABLED if url else UpdateIssue.NO_SOURCE
            if not url and 'no-enumerate' in options:
                issue = UpdateIssue.LOCAL_BUNDLE
            for row in group:
                row['update_issue'] = issue
            continue
        try:
            pending = _updates(scope, origin)
            if not pending.strip():
                continue
            fresh = False
            try:
                _read('update', '--' + scope, '--appstream', '--', origin)
            except (OSError, subprocess.SubprocessError) as exc:
                # The commit is authoritative even when AppStream has no version.
                logging.getLogger(__name__).warning('Flatpak catalogue refresh: %s', exc)
            else:
                pending = _updates(scope, origin)
                fresh = True
            for line in pending.splitlines():
                ref, remote, commit, *version = line.split('\t')
                row = rows.get((ref, remote))
                if row and remote == origin and commit and commit != row['commit']:
                    row.update(update=True, target_commit=commit,
                               latest_version=catalogue_version(row['version'], version[0])
                               if fresh and version else None)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            failed(group, exc)


def deployments(online, *, with_status=False):
    check_errors = []
    with ThreadPoolExecutor(max_workers=2) as pool:
        tasks = {scope: pool.submit(inventory, scope, online, check_errors) for scope in ('system', 'user')}
        rows = []
        complete = True
        for scope, task in tasks.items():
            try:
                rows.extend(task.result())
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                complete = False
                logging.getLogger(__name__).warning('Cannot list Flatpak installation (%s): %s', scope, exc)
        from dylathleen.gems.flatpak.runtimes import annotate_runtimes
        annotate_runtimes(rows, complete)
        return (rows, complete, not check_errors) if with_status else rows
