"""Plan before uninstall, then retire only the reviewed resources of a confirmed removal."""
import json
import logging
import os
from copy import copy
from dataclasses import dataclass, replace
from pathlib import Path
from uuid import uuid4

from PyQt5.QtCore import QStandardPaths

from dylathleen.commons import menu_files, menu_icons
from dylathleen.commons.desktop_entry import unescape
from dylathleen.commons.icon_choices import IconChoice, IconChoices, _read, icon_key
from dylathleen.commons.icons import MAX_LOCAL_BYTES
from dylathleen.commons.menu_entries import MenuError, desktop_name, directories
from dylathleen.commons.window_files import Overrides, folder, journal
from dylathleen.commons.window_icons import desktop_entries

_LOG = logging.getLogger(__name__)


def removed_key(model):
    # The controller clears installed before returning even on partial success.
    snapshot = copy(model)
    snapshot.installed = True
    return icon_key(snapshot)


def _window(fd, key):
    try:
        return json.loads(_read(fd, journal(key), 65536))
    except FileNotFoundError:
        return None


def _check_copy(fd, name, digest):
    identity, data = menu_files.read_at(fd, name, MAX_LOCAL_BYTES)
    if not identity:
        return
    handle = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=fd)
    try:
        if (identity[-1] != digest or not data.startswith(b'\x89PNG\r\n\x1a\n')
                or menu_files.marker(handle) != dict(identity=identity, token='personal')):
            raise MenuError()
    finally:
        os.close(handle)
    return identity


def _prune(fd, index, choice, *, moved_from=None):
    # Never sweep a directory. Only the exact digest in the confirmed plan is eligible.
    if any(IconChoice(**record).digest == choice.digest for record in index.values()):
        return
    name = choice.filename
    before = _check_copy(fd, name, choice.digest)
    if not before:
        return
    # A conflict can refer to either side of an interrupted menu switch. In
    # particular the previous digest need not be present in the new record.
    if any(file.startswith('.menu-conflict-') for file in os.listdir(fd)):
        raise MenuError()
    config = Path(os.getenv('XDG_CONFIG_HOME') or Path.home() / '.config')
    if not config.is_absolute():
        raise MenuError()
    desktop = Path(QStandardPaths.writableLocation(QStandardPaths.DesktopLocation))
    # Never expand a disabled or redirected desktop into a scan of the entire home or filesystem.
    if desktop == Path.home() or not desktop.is_relative_to(Path.home()) or '..' in desktop.parts or desktop.is_symlink():
        raise MenuError()
    roots = directories()
    if desktop != Path.home() / 'Desktop':
        roots = (*roots, desktop)
    reference = str(moved_from / name) if moved_from else name
    for _, _, data in desktop_entries(roots, config):
        if reference.replace('\\', '\\\\').encode() in data:
            raise MenuError()
        # A localized Icon or a desktop action may use an alias with an unrelated basename.
        for line in data.decode().splitlines():
            field, _, value = line.partition('=')
            if field.strip().startswith('Icon') and value.lstrip().startswith('/'):
                try:
                    info = os.stat(unescape(value.strip()))
                except FileNotFoundError:
                    continue
                if [info.st_dev, info.st_ino] == before[:2]:
                    raise MenuError()
    temporary = '.retired-' + uuid4().hex
    menu_files._rename(fd, name, temporary)
    try:
        if _check_copy(fd, temporary, choice.digest) != before:
            raise MenuError()
        os.unlink(temporary, dir_fd=fd)
    except Exception:
        menu_files._rename(fd, temporary, name)
        raise
    os.fsync(fd)


@dataclass
class Cleanup:
    key: str
    store: IconChoices
    choice: IconChoice | None
    window: dict | None
    resources: tuple
    enabled: bool = True
    detached: bool = False
    unlinking: bool = False

    def _remove(self, fd):
        index = self.store._index(fd)
        current = IconChoice(**index[self.key]) if self.key in index else None
        if self.unlinking and current == replace(self.choice, menu=None):
            # recover() may have completed the reviewed switch after a failed fsync.
            self.choice = current
            self.unlinking = False
        if current != (None if self.detached else self.choice):
            raise MenuError()
        if _window(fd, self.key) != self.window:
            raise MenuError()
        if current and current.menu:
            item = current.menu
            if item.get('managed'):
                # The AppImage controller owns the launcher and has already
                # removed it under the installation lock. Never unlink it here.
                if os.path.lexists(directories()[0] / desktop_name(item['name'])):
                    raise MenuError()
            else:
                self.unlinking = True
                self.choice = menu_icons.change(self.store, fd, index, self.key, None, current,
                                                replace(current, menu=None), False, None, None)
                self.unlinking = False
        if self.window:
            try:
                Overrides(fd, self.key).withdraw()
            finally:
                # A failed second size may leave the first one already withdrawn.
                self.window = _window(fd, self.key)
        if current:
            del index[self.key]
            self.store._publish(fd, index)
            self.detached = True
        if self.choice:
            _prune(fd, index, self.choice)

    def apply(self):
        """A retry never reruns uninstall or adopts a newer personal choice."""
        if not self.enabled:
            return True
        try:
            with self.store._directory(write=True) as fd:
                if fd is None:
                    return True
                self._remove(fd)
            return True
        except Exception:
            _LOG.warning('Personal icon cleanup incomplete', exc_info=True)
            return False


def plan(model):
    """A read-only preview. Even interrupted writes must not be replayed on cancellation."""
    key = icon_key(model)
    if not key:
        return
    store = IconChoices()
    resources = []
    try:
        with store._directory() as fd:
            if fd is None:
                return
            index = store._read_index(fd)
            if '_menu_pending' in index:
                raise MenuError()
            choice = IconChoice(**index[key]) if key in index else None
            window = _window(fd, key)
            if choice:
                resources.append(str(store.directory / choice.filename))
                if choice.menu and not choice.menu.get('managed'):
                    resources.append(str(directories()[0] / desktop_name(choice.menu['name'])))
            if window:
                if window['key'] != key or 'pending' in window:
                    raise MenuError()
                resources.extend(str(folder(size, Path(window['root'])) / (window['instance'] + '.png'))
                                 for size in window['files'])
            if resources:
                return Cleanup(key, store, choice, window, tuple(resources))
    except Exception:
        _LOG.warning('Cannot preview personal icon cleanup', exc_info=True)
        return Cleanup(key, store, None, None, (), enabled=False)
