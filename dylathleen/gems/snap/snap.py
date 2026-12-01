import re
import shlex
import shutil
from io import StringIO
from pathlib import Path
from typing import Tuple, Optional

import yaml

from dylathleen.commons.desktop_entry import DesktopEntry, LaunchCommand, executable_path
from dylathleen.commons.installed_files import InstalledFiles
from dylathleen.commons.system import SimpleProcess


def is_installed() -> bool:
    return bool(shutil.which('snap'))


def uninstall_and_stream(app_name: str, root_password: Optional[str]) -> SimpleProcess:
    return SimpleProcess(cmd=('snap', 'remove', app_name),
                         root_password=root_password,
                         lang=None,
                         shell=True)


def install_and_stream(app_name: str, confinement: str, root_password: Optional[str], channel: Optional[str] = None) -> SimpleProcess:

    install_cmd = ['snap', 'install', app_name]  # default

    if confinement == 'classic':
        install_cmd.append('--classic')

    if channel:
        install_cmd.append(f'--channel={channel}')

    return SimpleProcess(install_cmd, root_password=root_password, shell=True, lang=None)


def downgrade_and_stream(app_name: str, root_password: Optional[str]) -> SimpleProcess:
    return SimpleProcess(cmd=('snap', 'revert', app_name),
                         root_password=root_password,
                         shell=True,
                         lang=None)


def refresh_and_stream(app_name: str, root_password: Optional[str], channel: Optional[str] = None) -> SimpleProcess:
    cmd = ['snap', 'refresh', app_name]

    if channel:
        cmd.append(f'--channel={channel}')

    return SimpleProcess(cmd=cmd,
                         root_password=root_password,
                         lang=None,
                         shell=True)


SNAP_MOUNTS = (Path('/snap'), Path('/var/lib/snapd/snap'))
NAME = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9-]*')
INSTANCE = re.compile(r'[a-z0-9][a-z0-9-]*(?:_[a-z0-9]+)?')
# This store command has neither a desktop entry nor a terminal flag in snapd.
TERMINAL_APPS = {('UgRB8x3LtPA9L2Qo4G26ozMRImexxYzM', 'btop')}
GRAPHICAL_PLUGS = {'x11', 'wayland', 'mir'}


def _mount(name):
    if INSTANCE.fullmatch(name):
        return next((mount for mount in SNAP_MOUNTS if (mount / name / 'current').is_dir()), None)


def _metadata(directory):
    try:
        path = directory / 'meta/snap.yaml'
        if path.stat().st_size <= 1024 * 1024:
            data = yaml.safe_load(path.read_text(encoding='utf-8'))
            if isinstance(data, dict):
                return data
    except (OSError, UnicodeError, yaml.YAMLError):
        pass
    return {}


def _app_metadata(data, name):
    apps = data.get('apps')
    app = apps.get(name) if isinstance(apps, dict) else None
    return app if isinstance(app, dict) else {}


def _qualified_name(snap_name, app_name):
    return snap_name if app_name == snap_name.split('_', 1)[0] else f'{snap_name}.{app_name}'


def _desktop_command(path, target, snap_path):
    entry = DesktopEntry.read(Path(path)) if path and Path(path).is_absolute() else None
    if not entry:
        return None

    command = entry.command({})
    argv = (snap_path, 'run', target)
    if command:
        prefix = command.argv.index(command.executable)
        tail = command.argv[prefix + 1:]
        wrappers = {str(mount / 'bin' / target) for mount in SNAP_MOUNTS}
        if command.executable in wrappers:
            argv = (*command.argv[:prefix], *argv, *tail)
            return LaunchCommand(argv, entry.terminal, snap_path, path, command.cwd, target, prefix + 3)
        if command.executable == snap_path and tail[:2] == ('run', target):
            return LaunchCommand(command.argv, entry.terminal, snap_path, path, command.cwd, target, prefix + 3)

    return LaunchCommand(argv, entry.terminal, snap_path, path, selector=target, arguments_from=3)


def launch_choices(name, snap_id, apps):
    snap_path = executable_path('snap')
    if not snap_path or not INSTANCE.fullmatch(name):
        return ()
    mount = _mount(name)
    data = _metadata(mount / name / 'current') if mount else {}
    choices = {}
    for app in apps:
        command = app.get('name') or ''
        if not NAME.fullmatch(command):
            continue
        metadata = _app_metadata(data, command)
        if app.get('daemon') or metadata.get('daemon'):
            continue

        target = _qualified_name(name, command)
        launch = _desktop_command(app.get('desktop-file'), target, snap_path)
        if not launch:
            plugs = metadata.get('plugs')
            plugs_map = data.get('plugs')
            plugs_map = plugs_map if isinstance(plugs_map, dict) else {}
            graphical = False
            for plug in plugs if isinstance(plugs, list) else ():
                if isinstance(plug, str):
                    info = plugs_map.get(plug)
                    interface = info.get('interface', plug) if isinstance(info, dict) else plug
                    if isinstance(interface, str) and interface in GRAPHICAL_PLUGS:
                        graphical = True
                        break
            terminal = True if (snap_id, command) in TERMINAL_APPS else False if graphical else None
            launch = LaunchCommand((snap_path, 'run', target), terminal, snap_path, selector=target, arguments_from=3)
        choices[target] = launch
    return tuple(sorted(choices.items()))


def application_files(name, command, apps):
    mount = _mount(name)
    if mount:
        directory = mount / name / 'current'
        wrapper = mount / 'bin' / command
        app_name = command.split('.', 1)[-1] if '.' in command else name.split('_', 1)[0]
        app = _app_metadata(_metadata(directory), app_name)
        launcher = wrapper
        try:
            executable = Path(shlex.split(app['command'])[0])
            if not executable.is_absolute() and '..' not in executable.parts and (directory / executable).is_file():
                launcher = directory / executable
        except (KeyError, ValueError, TypeError, IndexError, AttributeError):
            pass  # The public snap launcher also works with incomplete metadata.
        entries = [app.get('desktop-file') for app in apps]
        return InstalledFiles.collect(directory, launcher, wrapper, *entries)


def is_api_available() -> Tuple[bool, str]:
    output = StringIO()
    for o in SimpleProcess(('snap', 'search'), lang=None).instance.stdout:
        if o:
            output.write(o.decode())

    output.seek(0)
    output = output.read()
    return 'error:' not in output, output
