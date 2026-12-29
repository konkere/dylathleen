"""Optional titles for the package table and inspector. Never use these as package names or IDs."""
import configparser
import os
import stat
import zlib
from pathlib import Path
from xml.etree import ElementTree

from dylathleen.commons.desktop_entry import unescape
from dylathleen.commons.icons import confined_file
from dylathleen.commons.menu_entries import read_source


def metadata_name(value):
    if isinstance(value, str):
        value = value.strip()
        if value and len(value) <= 256 and value.isprintable():
            return value


def _desktop(path, language, identifier, identity):
    parser = configparser.ConfigParser(interpolation=None, delimiters=('=',), empty_lines_in_values=False)
    parser.optionxform = str
    try:
        parser.read_string(read_source(path).decode('utf-8'))
        entry = parser['Desktop Entry']
        if (parser.defaults() or entry.get('Type') != 'Application' or entry.get('Hidden') == 'true'
                or any(entry.get(key) != value for key, value in identity.items())):
            return
        for suffix in (f'[{language}]', ''):
            name = metadata_name(unescape(entry.get('Name' + suffix, '')))
            if name:
                # Only drop a category if the remaining text matches the package.
                generic = metadata_name(unescape(entry.get('GenericName' + suffix, '')))
                if generic:
                    short = name.removeprefix(generic + ' ').removesuffix(' ' + generic)
                    if short.casefold() == identifier.casefold():
                        return short
                return name
    except (OSError, ValueError, KeyError, configparser.Error):
        return


def _appstream(path, app_id):
    # Read only this deployment's component, never the whole remote catalogue.
    limit = 1024 * 1024
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), 'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            return
        decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
        data = decoder.decompress(stream.read(limit + 1), limit + 1)
    if not decoder.eof or len(data) > limit or b'\x00' in data or b'<!DOCTYPE' in data:
        return
    root = ElementTree.fromstring(data.decode('utf-8'))
    entries = [root] if root.tag == 'component' else root.findall('component')
    matches = [c for c in entries if c.findtext('id') in (app_id, app_id + '.desktop')]
    if len(matches) == 1:
        return matches[0]


def _localized(component, field, language):
    def locale_key(value):
        return value.replace('-', '_').casefold() if isinstance(value, str) else ''

    names = {locale_key(node.get('{http://www.w3.org/XML/1998/namespace}lang')): metadata_name(node.text)
             for node in component.findall(field)}
    key = locale_key(language)
    return names.get(key) or names.get(key.partition('_')[0]) or names.get('')


def _short_title(name, identifier):
    if not name:
        return
    # Use an acronym only when both the identifier and the full title corroborate it.
    if (identifier.isupper() and len(identifier) >= 3
            and identifier == ''.join(word[0] for word in name.split())):
        return identifier
    if identifier.casefold() in (name.casefold() + 'desktop', name.casefold() + '-desktop'):
        return name + ' Desktop'
    return name


def flatpak_names(model, language):
    """Read both labels from one deployment, even when the desktop file already supplies the title."""
    from dylathleen.gems.flatpak.icons import installation_root
    from dylathleen.gems.flatpak.launchers import FlatpakTarget

    if not model.installed or not model.is_application():
        return None, None
    title = None
    try:
        target = FlatpakTarget.for_package(model)
        root = installation_root(target.installation)
        if not root.is_absolute() or (model.ref and model.ref.removeprefix('app/') != target.ref):
            return None, None
        branch = root.resolve() / 'app' / target.ref
        active = (branch / 'active').resolve(strict=True)
        if active.parent != branch or (model.commit and not active.name.startswith(model.commit)):
            return None, None
        desktop = confined_file(active / 'export/share/applications' / (target.id + '.desktop'), active)
        name = desktop and _desktop(desktop, language, target.command_hint, {'X-Flatpak': target.id})
        title = _short_title(name, target.command_hint)
        xml = confined_file(active / 'files/share/app-info/xmls' / (target.id + '.xml.gz'), active)
        component = xml and _appstream(xml, target.id)
        if component is not None:
            if not title:
                title = _short_title(_localized(component, 'name', language), target.command_hint)
            developer = (_localized(component, 'developer/name', language)
                         or _localized(component, 'developer_name', language))
            return title, developer
    except (OSError, RuntimeError, ValueError, ElementTree.ParseError, zlib.error):
        pass
    return title, None


def flatpak_title(model, language):
    return flatpak_names(model, language)[0]


def snap_title(model, language):
    from dylathleen.gems.snap.icons import DESKTOP_DIR

    # The main command belongs to the instance. A secondary launcher or a user's
    # preferred command must not rename the entire application.
    if not model.installed or not model.is_application() or not model.name or '_' in model.name:
        return
    files = [cmd.get('desktop-file') for cmd in model.snap_commands
             if cmd.get('name') == model.name and not cmd.get('daemon')]
    if len(files) == 1 and isinstance(files[0], str):
        path = confined_file(Path(files[0]), DESKTOP_DIR)
        if path:
            identity = {'X-SnapInstanceName': model.name, 'X-SnapAppName': model.name}
            name = _desktop(path, language, model.name, identity)
            if name and name.casefold() == model.name + ' [snap]':
                return name.rsplit(' ', 1)[0]
            return _short_title(name, model.name)
