"""Find a host desktop entry for a single installation. Never execute its contents."""
import configparser
import logging
import os
import re
import stat
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from dylathleen.commons.desktop_entry import application_dirs, desktop_argv, path_identity, unescape

LIMIT = 256 * 1024
_ICON = re.compile(r'^[ \t]*(Icon(?:\[[^\]\r\n]+\])?)[ \t]*=.*$', re.M)


class MenuError(ValueError):
    def __init__(self, reason='conflict'):
        super().__init__(reason)
        self.reason = reason
        self.personal_saved = False


class ExternalEdit(MenuError):
    """The public entry has ceased to be ours. No switch has been started."""


def desktop_name(name):
    if (not isinstance(name, str) or not name.endswith('.desktop') or name.startswith('.')
            or Path(name).name != name or any(ord(char) < 32 for char in name)):
        raise MenuError()
    return name


def directories():
    roots = application_dirs()
    home = Path(os.environ.get('XDG_DATA_HOME') or Path.home() / '.local/share')
    if not roots or roots[0] != home / 'applications' or '..' in home.parts:
        raise MenuError()
    return roots


def read_source(path):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK), 'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o002 or not 0 < info.st_size <= LIMIT:
            raise MenuError()
        data = stream.read(LIMIT + 1)
        if len(data) != info.st_size or b'\0' in data:
            raise MenuError()
        return data


@dataclass(frozen=True)
class Entry:
    path: Path
    data: bytes
    fields: dict
    argv: tuple

    @property
    def digest(self):
        return sha256(self.data).hexdigest()

    @classmethod
    def parse(cls, path, data, *, managed=False):
        parser = configparser.ConfigParser(interpolation=None, delimiters=('=',), empty_lines_in_values=False)
        parser.optionxform = str
        try:
            parser.read_string(data.decode('utf-8'))
            fields = dict(parser['Desktop Entry'])
            if (parser.defaults() or parser.sections()[0] != 'Desktop Entry' or not fields.get('Name')
                    or fields.get('Type') != 'Application' or any(fields.get(k, '').lower() in ('true', '1')
                                                                for k in ('Hidden', 'NoDisplay'))):
                raise MenuError('unavailable')
            for section in parser.values():
                # %i expands the icon into argv. %k changes when copied into the user layer.
                command = unescape(section.get('Exec', '')).replace('%%', '')
                if '%i' in command or (not managed and '%k' in command):
                    raise MenuError('arguments')
                if any('\n' in value for value in section.values()):
                    raise MenuError()
            argv = desktop_argv(fields['Exec'], fields['Name'], fields.get('Icon'), path)
            return cls(path, data, fields, argv)
        except (configparser.Error, KeyError, UnicodeError) as error:
            raise MenuError('unavailable') from error

    def render(self, icon):
        if not icon.is_absolute() or any(ord(c) < 32 for c in str(icon)):
            raise MenuError()
        value = str(icon).replace('\\', '\\\\')
        text = self.data.decode('utf-8')
        main = re.search(r'^\[Desktop Entry\][ \t]*\r?\n.*?(?=^\[|\Z)', text, re.M | re.S)
        if not main:
            raise MenuError()
        newline = '\r\n' if '\r\n' in text else '\n'
        section = _ICON.sub(lambda m: f'{m[1]}={value}' + ('\r' if m[0].endswith('\r') else ''), main[0])
        if 'Icon' not in self.fields:
            start = section.index('\n') + 1
            section = section[:start] + 'Icon=' + value + newline + section[start:]
        data = (text[:main.start()] + section + text[main.end():]).encode()
        if len(data) > LIMIT:
            raise MenuError()
        return data


def _flatpak(model):
    from dylathleen.gems.flatpak.icons import installation_root
    from dylathleen.gems.flatpak.launchers import FlatpakTarget

    target = FlatpakTarget.for_package(model)
    root = installation_root(target.installation)
    branch = root / 'app' / target.ref
    active = (branch / 'active').resolve(strict=True)
    if active.parent != branch.resolve() or (model.commit and not active.name.startswith(model.commit)):
        raise MenuError()
    folder = root / 'exports/share/applications'
    path = folder / (target.id + '.desktop')
    if (not root.is_absolute() or path.resolve(strict=True) != active / 'export/share/applications' / path.name
            or any(folder.glob(target.id + '.*.desktop'))):
        raise MenuError('unavailable')
    entry = Entry.parse(path, read_source(path))
    if (entry.fields.get('X-Flatpak') != target.id or entry.argv[:2] != ('/usr/bin/flatpak', 'run')
            or target.id not in entry.argv or '--branch=' + target.branch not in entry.argv
            or '--arch=' + target.arch not in entry.argv):
        raise MenuError()
    return entry


def _snap(model):
    from dylathleen.gems.snap import icons, snap
    from dylathleen.gems.snap.snapd import SnapdClient

    command = model.launch_state.command
    if not command or not command.desktop or not command.selector or not snap.INSTANCE.fullmatch(model.name):
        raise MenuError('unavailable')
    path = Path(command.desktop)
    if path.parent != icons.DESKTOP_DIR or path.is_symlink():
        raise MenuError()
    client = SnapdClient(logging.getLogger(__name__))
    try:
        current = next((app for app in client.list_all_snaps() if app['name'] == model.name), None)
    finally:
        client.session.close()
    if (not current or str(current.get('revision')) != str(model.rev)
            or (current.get('id') if model.id else current.get('install-date')) != (model.id or model.install_date)):
        raise MenuError()
    entry = Entry.parse(path, read_source(path))
    app = entry.fields.get('X-SnapAppName', '')
    if (entry.fields.get('X-SnapInstanceName') != model.name or not snap.NAME.fullmatch(app)
            or snap._qualified_name(model.name, app) != command.selector):
        raise MenuError()
    return entry


def _native(model, roots, previous):
    selected = model.launch_profile.desktop
    paths = {Path(c.desktop) for _, c in model.launch_choices if c.desktop and (not selected or c.desktop == selected)}
    if len(paths) != 1:
        raise MenuError('unavailable')
    path = paths.pop()
    if previous and path == roots[0] / previous['name']:
        path = Path(previous['source'])
    if path.is_symlink() or not any(path.is_relative_to(root) for root in roots[1:]):
        raise MenuError('unavailable')
    if model.get_type() == 'debget':
        from dylathleen.gems.debget import catalogue
        if (catalogue.installed_architectures([model.deb_name]).get(model.deb_name) != model.architecture
                or str(path) not in catalogue.installed_files(model.deb_name)):
            raise MenuError()
    else:
        from dylathleen.gems.bin.client import BinRegistry
        from dylathleen.commons.desktop_entry import DesktopEntry
        current = BinRegistry(model.system).read()['bins'].get(model.key)
        desktop = DesktopEntry.read(path)
        command = desktop.command({}) if desktop else None
        if (current != model.entry or not command or not model.executable()
                or path_identity(command.executable) != path_identity(model.path)):
            raise MenuError()
    return Entry.parse(path, read_source(path))


def _matches(folder, name):
    # foo-bar.desktop and foo/bar.desktop are the same desktop ID. Do not
    # recursively traverse every applications directory on each save.
    direct = folder / name
    if os.path.lexists(direct):
        yield direct
    for pos, char in enumerate(name):
        if char == '-' and name[:pos] not in ('', '.', '..'):
            subdir = folder / name[:pos]
            if subdir.is_dir():
                yield from _matches(subdir, name[pos + 1:])


def source_for(model, previous=None):
    roots = directories()
    backend = model.get_type()
    if backend == 'flatpak':
        entry = _flatpak(model)
    elif backend == 'snap':
        entry = _snap(model)
    elif backend in ('bin', 'debget'):
        entry = _native(model, roots, previous)
    else:
        raise MenuError('unavailable')
    for root in roots[1:]:
        if entry.path.is_relative_to(root):
            name = desktop_name('-'.join(entry.path.relative_to(root).parts))
            break
    else:
        raise MenuError('unavailable')
    if previous and previous['name'] != name:
        raise MenuError()
    for root in roots:
        matches = list(_matches(root, name))
        if root == roots[0]:
            if matches != ([root / name] if previous else []):
                raise MenuError()
        elif matches:
            if matches != [entry.path]:
                raise MenuError('unavailable')
            return name, entry
    raise MenuError('unavailable')
