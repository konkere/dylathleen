"""Match a local X client to one current installation, independently of window titles."""
import configparser
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from dylathleen.commons.desktop_entry import executable_path
from dylathleen.commons.menu_entries import directories, Entry, read_source, source_for, MenuError


@dataclass(frozen=True)
class Target:
    backend: str
    path: Path
    desktop: Path | None = None
    startup: str = ''
    label: str = ''

    def binary(self, name):
        """Only direct executables in the verified deployment can supply an extra instance."""
        if self.backend not in ('flatpak', 'snap') or self.startup or not self.label:
            return
        path = self.path / 'bin' / name
        if (Path(name).name == name and path.is_file() and os.access(path, os.X_OK)
                and path.resolve(strict=True) == path):
            return path

    def matches_binary(self, window):
        if window['group'] != self.label or not window['instance'] or window['pid'] <= 0:
            return False
        try:
            binary = self.binary(window['instance'])
            return bool(binary and (Path('/proc') / str(window['pid']) / 'exe').samefile(binary))
        except OSError:
            return False

    @property
    def binding(self):
        info = self.path.stat()
        return [str(self.path), info.st_dev, info.st_ino, info.st_mtime_ns, self.startup]

    def owns(self, pid):
        if pid <= 0:
            return False
        proc = Path('/proc') / str(pid)
        try:
            if proc.stat().st_uid != os.geteuid():
                return False
            exe = proc / 'exe'
            if self.backend == 'flatpak':
                # Compare the live mount, not a namespace-local PID or an app ID alone.
                return (proc / 'root/app').samefile(self.path)
            if self.backend == 'snap':
                return exe.resolve(strict=True).is_relative_to(self.path)
            if exe.samefile(self.path):
                return True
            if self.backend == 'AppImage':
                env = dict(item.split(b'=', 1) for item in (proc / 'environ').read_bytes().split(b'\0') if b'=' in item)
                mount = Path(os.fsdecode(env[b'APPDIR']))
                return (env[b'APPIMAGE'] == os.fsencode(self.path) and mount.name.startswith('.mount_')
                        and mount.is_mount() and exe.resolve(strict=True).is_relative_to(mount))
        except (OSError, KeyError, ValueError):
            return False
        return False


def _flatpak(model):
    from dylathleen.gems.flatpak.icons import installation_root
    from dylathleen.gems.flatpak.launchers import FlatpakTarget

    target = FlatpakTarget.for_package(model)
    output = subprocess.check_output(['/usr/bin/flatpak', 'list', '--app', '--all',
                                      '--columns=application,arch,branch,origin,installation,active'],
                                     timeout=5, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                     text=True, env=dict(os.environ, LC_ALL='C.UTF-8'))
    rows = [row.split('\t') for row in output.splitlines() if row.split('\t')[0] == target.id]
    active = (installation_root(target.installation) / 'app' / target.ref / 'active').resolve(strict=True)
    if len(rows) > 1:
        raise MenuError('multiple')
    if (not rows or len(rows[0]) != 6 or not model.origin or
            rows[0][1:5] != [target.arch, target.branch, model.origin, target.installation]
            or not rows[0][5] or not active.name.startswith(rows[0][5])):
        raise MenuError()
    return active / 'files'


def identify(model, choice):
    backend = model.get_type()
    if backend == 'AppImage':
        from dylathleen.gems.appimage import INSTALLATION_DIR
        from dylathleen.gems.appimage.config import AppImageConfigManager
        from dylathleen.gems.appimage.launchers import AppImageTarget
        from dylathleen.gems.appimage.menu import name_for

        root = AppImageConfigManager().installation_root(INSTALLATION_DIR)
        image = AppImageTarget(model.install_id).executable(root)
        if image.parent != Path(model.install_dir):
            raise MenuError()
        return Target(backend, image, directories()[0] / name_for(model))
    if backend == 'bin':
        from dylathleen.gems.bin.client import BinRegistry
        entries = BinRegistry(model.system).read()['bins']
        path = Path(model.path)
        if (entries.get(model.key) != model.entry or not model.executable() or path.is_symlink()
                or path.stat().st_nlink != 1):
            raise MenuError()
        return Target(backend, path)

    _, entry = source_for(model, choice.menu if choice else None)
    if backend == 'flatpak':
        path = _flatpak(model)
    elif backend == 'snap':
        from dylathleen.gems.snap import snap
        mount = snap._mount(model.name)
        if not mount:
            raise MenuError()
        root = mount.resolve() / model.name
        path = (root / 'current').resolve(strict=True)
        if path.parent != root or path.name != str(model.rev):
            raise MenuError()
    elif backend == 'debget':
        from dylathleen.gems.debget import catalogue
        path = Path(executable_path(entry.argv[0])).resolve(strict=True)
        if str(path) not in catalogue.installed_files(model.deb_name):
            raise MenuError()
    else:
        raise MenuError()
    return Target(backend, path, entry.path, entry.fields.get('StartupWMClass', ''), entry.fields.get('Name', ''))


def _default_command(target, app, args):
    """Check the default of the unique active deployment established in _flatpak."""
    metadata = target.path.parent / 'metadata'
    if metadata.is_symlink():
        return
    config = configparser.ConfigParser(interpolation=None, delimiters=('=',))
    config.optionxform = str
    config.read_string(read_source(metadata).decode())
    section = config['Application']
    command = section.get('command')
    if (config.defaults() or section.get('name') != app or not command or args[-1:] != (app,)
            or not re.fullmatch(r'[A-Za-z0-9_./+-]+', command)):
        return
    # source_for has already matched the required arch and branch to the installation.
    options = args[2:-1]
    if (len(options) == 2 or len(options) == 3 and '--command=' + command in options):
        return command


def same_launcher(path, data, target, *, panel, panel_flatpak):
    """Exempt only StartupWMClass. Never use a secondary entry to launch or change a file."""
    if not target.desktop or not target.startup or read_source(path) != data:
        return False
    source = target.desktop
    entry = Entry.parse(path, data)
    if entry.fields.get('StartupWMClass') != target.startup:
        return False
    if path.is_symlink() and path.resolve(strict=True) == source.resolve(strict=True):
        return data == read_source(source)
    if target.backend != 'flatpak':
        return False
    original = Entry.parse(source, read_source(source))
    app = original.fields.get('X-Flatpak')
    if not app or entry.fields.get('X-Flatpak', app) != app or source.name != app + '.desktop':
        return False
    args = original.argv
    if args[-4:] == ('--file-forwarding', app, '@@u', '@@'):
        args = (*args[:-4], app)
    if path.is_symlink():
        # A link to the original desktop inside /app can have an unwrapped Exec.
        inner = target.path / 'share/applications' / source.name
        if path.resolve(strict=True) != inner:
            return False
        command = _default_command(target, app, args)
        return bool(command and entry.argv == (command,) and
                    entry.fields['Exec'] in (command, *(command + ' %' + code for code in 'uUfF')))
    if (not panel or not re.fullmatch(r'launcher-[0-9]+', path.parent.name)
            or path.stat().st_uid != os.geteuid() or entry.fields.get('X-XFCE-Source') != source.as_uri()):
        return False
    if entry.fields.get('X-Flatpak') == app and entry.argv in (args, original.argv):
        if entry.fields['Exec'] == original.fields['Exec'] or '%' not in entry.fields['Exec']:
            return True
    # Match the entire raw command. Field-code expansion must not hide options or extra arguments.
    command = entry.fields['Exec']
    if command != '/usr/bin/flatpak run ' + app and not (panel_flatpak and command == 'flatpak run ' + app):
        return False
    return bool(_default_command(target, app, args))
