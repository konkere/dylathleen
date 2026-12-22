"""Carry the linked menu icon through AppImage replacement and directory moves."""
import json
import os
import re
from copy import copy
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from dylathleen.commons import menu_files
from dylathleen.commons.icon_choices import IconChoice, IconChoices, icon_key
from dylathleen.commons.menu_entries import desktop_name, directories, Entry, MenuError
from dylathleen.gems.appimage import installation, util
from dylathleen.gems.appimage.launchers import AppImageTarget

_MAIN = re.compile(r'^\[Desktop Entry\][ \t]*\r?\n.*?(?=^\[|\Z)', re.M | re.S)
_ICON = re.compile(r'^[ \t]*(Icon(?:\[[^\]\r\n]+\])?)[ \t]*=[^\r\n]*', re.M)


def name_for(model):
    name = model.desktop_entry or f'dylathleen_appimage_{model.get_clean_name()}.desktop'
    if not desktop_name(name).startswith('dylathleen_appimage_'):
        raise MenuError()
    return name


def _stock(data, fields):
    """Only restore original Icon lines, never an Exec or an entire stored launcher."""
    text = data.decode()
    main = _MAIN.search(text)
    if not main:
        raise MenuError()

    def restore(match):
        key = match[1]
        original = fields[key]
        if not (line := _ICON.fullmatch(original)) or line[1] != key:
            raise MenuError()
        return original

    section = main[0]
    if 'Icon' not in fields:
        section = re.sub(r'^Icon=[^\n]*\n', '', section, count=1, flags=re.M)
    section = _ICON.sub(restore, section)
    return (text[:main.start()] + section + text[main.end():]).encode()


@dataclass(frozen=True)
class Managed:
    name: str
    image: Path
    install_id: str
    logo: str | None
    digest: str | None = None

    def original(self, folder, previous):
        identity, data = menu_files.read_at(folder, self.name)
        if not identity:
            raise MenuError()
        path = directories()[0] / self.name
        handle = os.open(self.name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=folder)
        try:
            mark = menu_files.marker(handle)
        finally:
            os.close(handle)
        if previous:
            if (not mark or mark.get('token') != previous['revision'] or mark.get('identity') != identity
                    or mark.get('installation') != self.install_id):
                raise MenuError()
            data = _stock(data, mark['icons'])
        elif mark:
            raise MenuError()
        entry = Entry.parse(path, data, managed=True)
        if (entry.argv[0] != str(self.image) or (self.digest and self.digest != entry.digest)
                or (self.logo and entry.fields.get('Icon') != util.desktop_string(self.logo))):
            raise MenuError()
        return identity, entry

    def render(self, stock, icon):
        main = _MAIN.search(stock.data.decode())
        if not main or stock.argv[0] != str(self.image):
            raise MenuError()
        fields = {m[1]: m[0] for m in _ICON.finditer(main[0])}
        return stock.render(icon), dict(installation=self.install_id, icons=fields)


@contextmanager
def lock(model):
    # Always take the installation lock before the profile lock, as in the controller.
    from dylathleen.gems.appimage import controller
    if Path(controller.DESKTOP_ENTRIES_DIR) != directories()[0]:
        raise MenuError('unavailable')
    with installation.locked_root(controller.AppImageConfigManager(), controller.INSTALLATION_DIR,
                                  controller.DESKTOP_ENTRIES_DIR) as root:
        image = AppImageTarget(model.install_id).executable(root)
        data = json.loads((image.parent / 'data.json').read_text())
        name = name_for(model)
        if (data.get('name') != model.name or data.get('desktop_entry') != model.desktop_entry
                or data.get('version') != model.version or image.parent != Path(model.install_dir)):
            raise MenuError()
        yield Managed(name, image, model.install_id, data.get('icon_path'), data.get('desktop_hash'))


def linked(pkg, desktop, image):
    """Called under the installation lock, before touching any live integration files."""
    pkg = copy(pkg)
    if not pkg.install_id:
        pkg.install_id = installation.installation_id(image.parent / 'data.json', None)
    manifest = json.loads((image.parent / 'data.json').read_text())
    digest = manifest.get('desktop_hash')
    if (installation.installation_id(image.parent / 'data.json', manifest.get('install_id')) != pkg.install_id
            or manifest.get('desktop_entry') != pkg.desktop_entry or manifest.get('name') != pkg.name):
        raise MenuError()
    key = icon_key(pkg)
    store = IconChoices()
    if desktop.is_symlink() or (desktop.exists() and
                                (not desktop.is_file() or desktop.stat().st_nlink != 1
                                 or desktop.stat().st_uid != os.geteuid())):
        raise MenuError()
    with store._directory() as fd:
        record = store._index(fd).get(key)
        item = record.get('menu') if record else None
        if not item:
            if desktop.is_file() and not desktop.is_symlink():
                with desktop.open('rb') as stream:
                    if (menu_files.marker(stream.fileno()) or
                            (digest and sha256(stream.read(256 * 1024 + 1)).hexdigest() != digest)):
                        raise MenuError()
            return
        if (not item.get('managed') or desktop != directories()[0] / item['name']
                or item['name'] != name_for(pkg)):
            raise MenuError()
        choice = IconChoice(**record)
        if menu_files.png_stamp(fd, choice) != item['png']:
            raise MenuError()
        with menu_files.applications() as folder:
            menu_files.verify(folder, desktop.name, item)
            owner = Managed(desktop.name, image, pkg.install_id, manifest.get('icon_path'), digest)
            _, stock = owner.original(folder, item)
        return owner, stock, store.directory / choice.filename, item['revision']


def prepare(binding, path, stock):
    owner, _, icon, token = binding
    entry = Entry.parse(path, stock, managed=True)
    data, fields = owner.render(entry, icon)
    return data, dict(token=token, extra=fields)


def attach(handle, data, mark):
    info = os.fstat(handle)
    menu_files.mark(handle, menu_files.stamp(info, data), mark['token'], mark['extra'])


def move(binding, desktop, old, new, image):
    owner, stock, icon, token = binding
    original = stock.data.decode()
    moved = installation.desktop_contents(original, desktop, old, new, image)
    updated = Managed(owner.name, new / image.name, owner.install_id, None)
    after, fields = updated.render(Entry.parse(desktop, moved.encode(), managed=True), icon)
    _, previous = owner.render(stock, icon)
    return after.decode(), dict(token=token, extra=previous), dict(token=token, extra=fields), moved
