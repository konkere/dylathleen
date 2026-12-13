import os
import re
import select
import subprocess
import traceback
from datetime import datetime
from threading import Thread
from typing import List, Dict, Set, Iterable, Optional, Tuple

from dylathleen.api.exception import NoInternetException
from dylathleen.commons import system
from dylathleen.commons.app_launch import start_application
from dylathleen.commons.system import new_subprocess, run_cmd, SimpleProcess, ProcessHandler, DEFAULT_LANG
from dylathleen.commons.util import size_to_byte
from dylathleen.commons.version_util import map_str_version
from dylathleen.gems.flatpak import EXPORTS_PATH, VERSION_1_3, VERSION_1_2, VERSION_1_5, VERSION_1_12
from dylathleen.gems.flatpak.constants import FLATHUB_URL

RE_SEVERAL_SPACES = re.compile(r'\s+')
RE_HISTORY_COMMIT = re.compile(r'^ *Commit: *([0-9a-f]{64}) *$', re.M)
RE_REQUIRED_RUNTIME = re.compile(r'Required\s+runtime\s+.+\(([\w./]+)\)\s*.+\s+remote\s+([\w+./]+)')
OPERATION_UPDATE_SYMBOLS = {'i', 'u'}


def get_app_info_fields(app_id: str, branch: str, installation: str, fields: List[str] = [], check_runtime: bool = False):
    info = get_app_info(app_id, branch, installation)

    if not info:
        return {}

    info = re.findall(r'\w+:\s.+', info)
    data = {}
    fields_to_retrieve = len(fields) + (1 if check_runtime and 'ref' not in fields else 0)

    for field in info:

        if fields and fields_to_retrieve == 0:
            break

        field_val = field.split(':')
        field_name = field_val[0].lower()

        if not fields or field_name in fields or (check_runtime and field_name == 'ref'):
            data[field_name] = field_val[1].strip()

            if fields:
                fields_to_retrieve -= 1

        if check_runtime and field_name == 'ref':
            data['runtime'] = data['ref'].startswith('runtime/')

    return data


def is_installed():
    version = get_version()
    return False if version is None else True


def get_version() -> Optional[Tuple[str, ...]]:
    res = run_cmd('flatpak --version', print_error=False)
    return map_str_version(res.split(' ')[1].strip()) if res else None


def get_app_info(app_id: str, branch: str, installation: str) -> Optional[str]:
    try:
        return run_cmd(f'flatpak info {app_id} {branch} --{installation}')
    except Exception:
        traceback.print_exc()
        return ''


def _read_machine(*args):
    return subprocess.check_output(('flatpak', *args), text=True, timeout=60, stderr=subprocess.DEVNULL,
                                   env={**os.environ, 'LC_ALL': 'C.UTF-8', 'LANGUAGE': ''})


def get_commit(app_ref: str, installation: str) -> Optional[str]:
    try:
        commit = _read_machine('info', '--' + installation, '--show-commit', app_ref).strip()
    except (OSError, subprocess.SubprocessError):
        return None
    if re.fullmatch(r'[0-9a-f]{64}', commit):
        return commit


def list_installed(version: Tuple[str, ...]) -> List[dict]:
    apps = []

    if version < VERSION_1_2:
        app_list = new_subprocess(('flatpak', 'list', '-d'), lang=None)

        for o in app_list.stdout:
            if o:
                data = o.decode().strip().split('\t')
                ref_split = data[0].split('/')
                runtime = 'runtime' in data[5]

                apps.append({
                    'id': ref_split[0],
                    'name': ref_split[0].split('.')[-1].capitalize(),
                    'ref': data[0],
                    'arch': ref_split[1],
                    'branch': ref_split[2],
                    'description': None,
                    'origin': data[1],
                    'runtime': runtime,
                    'installation': 'user' if 'user' in data[5] else 'system',
                    'version': ref_split[2] if runtime else None
                })

    else:
        name_col = '' if version < VERSION_1_3 else 'name,'
        cols = f'application,ref,arch,branch,description,origin,options,{name_col}version'
        app_list = new_subprocess(('flatpak', 'list', f'--columns={cols}'), lang=None)

        for o in app_list.stdout:
            if o:
                data = o.decode().strip().split('\t')
                runtime = 'runtime' in data[6]

                if version < VERSION_1_3:
                    name = data[0].split('.')[-1]

                    if len(data) > 7 and data[7]:
                        app_ver = data[7]
                    elif runtime:
                        app_ver = data[3]
                    else:
                        app_ver = None
                else:
                    name = data[7]

                    if len(data) > 8 and data[8]:
                        app_ver = data[8]
                    elif runtime:
                        app_ver = data[3]
                    else:
                        app_ver = None

                apps.append({'id': data[0],
                             'name': name,
                             'ref': data[1],
                             'arch': data[2],
                             'branch': data[3],
                             'description': data[4],
                             'origin': data[5],
                             'runtime': runtime,
                             'installation': 'user' if 'user' in data[6] else 'system',
                             'version': app_ver})
    return apps


def update(app_refs: Iterable[str], installation: str, version: Tuple[str, ...], related: bool = False, deps: bool = False) \
        -> SimpleProcess:
    cmd = ['flatpak', 'update', '-y', f'--{installation}']

    if not related:
        cmd.append('--no-related')

    if not deps:
        cmd.append('--no-deps')

    return SimpleProcess(cmd=[*cmd, '--', *app_refs], extra_paths={EXPORTS_PATH},
                         lang=DEFAULT_LANG if version < VERSION_1_12 else None)


def full_update(version: VERSION_1_12) -> SimpleProcess:
    return SimpleProcess(cmd=('flatpak', 'update', '-y'), extra_paths={EXPORTS_PATH},
                         lang=DEFAULT_LANG if version < VERSION_1_12 else None)


def uninstall(app_ref: str, installation: str, version: Tuple[str, ...]) -> SimpleProcess:
    return SimpleProcess(cmd=('flatpak', 'uninstall', app_ref, '-y', f'--{installation}'),
                         extra_paths={EXPORTS_PATH},
                         lang=DEFAULT_LANG if version < VERSION_1_12 else None)


def _new_updates() -> Dict[str, Set[str]]:
    return {'full': set(), 'partial': set()}


def list_updates_as_str(version: Tuple[str, ...]) -> Dict[str, Set[str]]:
    sys_updates, user_updates = _new_updates(), _new_updates()

    threads = []
    for type_, output in (('system', sys_updates), ('user', user_updates)):
        fill = Thread(target=fill_updates, args=(version, type_, output), daemon=True)
        fill.start()
        threads.append(fill)

    for t in threads:
        t.join()

    all_updates = _new_updates()

    for updates in (sys_updates, user_updates):
        if updates:
            for key, val in updates.items():
                if val:
                    all_updates[key].update(val)

    return all_updates


def list_required_runtime_updates(installation: str) -> Optional[List[Tuple[str, str]]]:
    """
    Return a list of tuples composed by the reference and the origin.
    e.g: ('runtime/org.gnome.Desktop/42/x86_64', 'flathub')
    """
    _, updates = system.execute(f'flatpak update --{installation}', shell=True,
                                custom_env=system.gen_env())

    if updates:
        return RE_REQUIRED_RUNTIME.findall(updates)


def fill_updates(version: Tuple[str, ...], installation: str, res: Dict[str, Set[str]]):
    if version < VERSION_1_2:
        try:
            output = run_cmd(f'flatpak update --no-related --no-deps --{installation}', ignore_return_code=True)

            if f'Updating in {installation}' in output:
                for line in output.split(f'Updating in {installation}:\n')[1].split('\n'):
                    if not line.startswith('Is this ok'):
                        res['full'].add('{}/{}'.format(installation, line.split('\t')[0].strip()))
        except Exception:
            traceback.print_exc()
    else:
        updates = new_subprocess(('flatpak', 'update', f'--{installation}', '--no-deps')).stdout

        reg = r'[0-9]+\.\s+.+'

        try:
            for o in new_subprocess(('grep', '-E', reg, '-o', '--color=never'), stdin=updates).stdout:
                if o:
                    line_split = o.decode().strip().split('\t')

                    if len(line_split) >= 5:
                        if version >= VERSION_1_5:
                            update_id = f'{line_split[2]}/{line_split[3]}/{installation}'

                            if len(line_split) >= 6:
                                update_id = f'{update_id}/{line_split[5]}'

                        elif version >= VERSION_1_2:
                            update_id = f'{line_split[2]}/{line_split[4]}/{installation}'

                            if len(line_split) >= 6:
                                update_id = f'{update_id}/{line_split[5]}'
                        else:
                            update_id = f'{line_split[2]}/{line_split[4]}/{installation}'

                        if version >= VERSION_1_3 and len(line_split) >= 6:
                            if line_split[4].strip().lower() in OPERATION_UPDATE_SYMBOLS:
                                if '(partial)' in line_split[-1]:
                                    res['partial'].add(update_id)
                                else:
                                    res['full'].add(update_id)
                        else:
                            res['full'].add(update_id)
        except Exception:
            traceback.print_exc()


def downgrade(app_ref: str, commit: str, installation: str, root_password: Optional[str], version: Tuple[str, ...]) -> SimpleProcess:
    cmd = ('flatpak', 'update', '--no-related', '--no-deps', f'--commit={commit}', app_ref, '-y', f'--{installation}')

    return SimpleProcess(cmd=cmd,
                         root_password=root_password if installation == 'system' else None,
                         extra_paths={EXPORTS_PATH},
                         lang=DEFAULT_LANG if version < VERSION_1_12 else None,
                         success_phrases={'Changes complete.', 'Updates complete.'} if version < VERSION_1_12 else None,
                         wrong_error_phrases={'Warning'} if version < VERSION_1_12 else None)


def get_app_commits_data(app_ref: str, origin: str, installation: str, full_str: bool = True) -> List[dict]:
    try:
        log = _read_machine('remote-info', '--log', '--' + installation, origin, app_ref)
    except (OSError, subprocess.SubprocessError) as error:
        raise NoInternetException() from error

    parts = RE_HISTORY_COMMIT.split(log)
    commits = []
    for commit, fields in zip(parts[1::2], parts[2::2]):
        details = dict(re.findall(r'^ *(Subject|Date): *(.*)$', fields, re.M))
        date = details.get('Date', '')
        try:
            date = datetime.strptime(date, '%Y-%m-%d %H:%M:%S %z').replace(tzinfo=None)
        except ValueError:
            pass
        commits.append({'commit': commit if full_str else commit[:8],
                        'subject': details.get('Subject', ''), 'date': date})
    return commits


def search(word: str, installation: str) -> List[dict]:
    try:
        arch = _read_machine('--default-arch').strip()
        output = _read_machine('search', '--' + installation, '--arch=' + arch,
                               '--columns=name,description,application,version,branch,remotes', '--', word)
    except (OSError, subprocess.SubprocessError):
        return []

    found = []
    for line in output.splitlines():
        fields = line.split('\t')
        if len(fields) != 6:
            continue
        name, description, app_id, version, branch, remotes = fields
        for origin in remotes.split(','):
            if app_id and branch and origin.strip():
                found.append(dict(name=name or app_id, description=description, id=app_id, version=version or None,
                                  latest_version=version or None, branch=branch, origin=origin.strip(), arch=arch,
                                  installation=installation))
    return found


def install(app_id: str, origin: str, installation: str, version: Tuple[str, ...]) -> SimpleProcess:
    return install_refs((app_id,), origin, installation, version)


def install_refs(app_refs: Iterable[str], origin: str, installation: str, version: Tuple[str, ...]) -> SimpleProcess:
    return SimpleProcess(cmd=('flatpak', 'install', '-y', f'--{installation}', '--', origin, *app_refs),
                         extra_paths={EXPORTS_PATH},
                         lang=DEFAULT_LANG if version < VERSION_1_12 else None,
                         wrong_error_phrases={'Warning'} if version < VERSION_1_12 else None)


def set_default_remotes(installation: str, root_password: Optional[str] = None) -> SimpleProcess:
    cmd = ('flatpak', 'remote-add', '--if-not-exists', 'flathub', f'{FLATHUB_URL}/repo/flathub.flatpakrepo',
           f'--{installation}')

    return SimpleProcess(cmd, root_password=root_password)


def has_remotes_set() -> bool:
    return bool(run_cmd('flatpak remotes').strip())


def list_remotes() -> Dict[str, Set[str]]:
    res = {'system': set(), 'user': set()}
    for scope in res:
        try:
            output = _read_machine('remotes', '--' + scope, '--columns=name')
            res[scope] = set(output.split())
        except (OSError, subprocess.SubprocessError):
            continue
    return res


def launch_args(app):
    args = ['flatpak', 'run', '--' + app.installation]
    if app.arch:
        args.append('--arch=' + app.arch)
    if app.branch:
        args.append('--branch=' + app.branch)
    return [*args, app.id]


def run(app, timeout_ms=10000) -> bool:
    """Confirm instance allocation, not application readiness or its eventual exit code."""
    args = launch_args(app)
    # Flatpak writes the instance ID and closes this dedicated fd during setup.
    # An unavailable ref exits without writing. Never capture the application's stderr.
    reader, writer = os.pipe()
    try:
        try:
            args.insert(2, f'--instance-id-fd={writer}')
            start_application(args, pass_fds=(writer,))
        finally:
            os.close(writer)
        events = select.poll()
        events.register(reader, select.POLLIN)
        if not events.poll(timeout_ms):
            raise TimeoutError
        return bool(os.read(reader, 64).strip())
    finally:
        os.close(reader)


def map_update_download_size(app_ids: Iterable[str], installation: str, version: Tuple[str, ...]) -> Dict[str, float]:
    success, output = ProcessHandler().handle_simple(SimpleProcess(('flatpak', 'update', f'--{installation}',
                                                                    '--no-deps')))
    if version >= VERSION_1_2:
        res = {}
        p = re.compile(r'^\d+.\t')
        p2 = re.compile(r'([0-9.?a-zA-Z]+\s?)')
        for l in output.split('\n'):
            if l:
                line = l.strip()

                if line:
                    found = p.match(line)

                    if found:
                        line_split = line.split('\t')
                        line_id = line_split[2].strip()

                        related_id = [appid for appid in app_ids if appid == line_id]

                        if related_id and len(line_split) >= 7:
                            size_tuple = p2.findall(line_split[6])

                            if size_tuple:
                                if version >= VERSION_1_5:
                                    size = size_tuple[0].split('?')

                                    if size and len(size) > 1:
                                        try:
                                            res[related_id[0].strip()] = size_to_byte(size[0], size[1].strip())
                                        except Exception:
                                            traceback.print_exc()
                                else:
                                    try:
                                        res[related_id[0].strip()] = size_to_byte(size_tuple[0], size_tuple[1].strip())
                                    except Exception:
                                        traceback.print_exc()
        return res
