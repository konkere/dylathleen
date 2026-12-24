"""Move one icon store. The atomic config.yml replacement commits the move."""
import errno
import json
import logging
import os
import re
from pathlib import Path

from dylathleen.commons import harbor, menu_files
from dylathleen.commons.icon_choices import IconChoice, IconChoices, _INDEX, _INDEX_LIMIT, _read, _write
from dylathleen.commons.icon_cleanup import _check_copy, _prune
from dylathleen.commons.icons import MAX_LOCAL_BYTES, decode
from dylathleen.commons.menu_entries import Entry, MenuError, desktop_name, directories
from dylathleen.commons.window_files import journal, themes, SIZES, _walk
from dylathleen.view.core.profile import get_profile

LOG = logging.getLogger(__name__)
_WINDOW = re.compile(r'\.window-[a-f0-9]{64}\.json')
_PNG = re.compile(r'[a-f0-9]{64}\.png')
_LIMIT = 4 * _INDEX_LIMIT


def _record(lock, state):
    data = json.dumps(state).encode()
    if len(data) > _LIMIT:
        raise ValueError('Harbor journal too large')
    _write(lock, harbor.JOURNAL, data, replace=True)
    os.fsync(lock)


def _identity(fd):
    info = os.fstat(fd)
    return [info.st_dev, info.st_ino]


def _verify_path(path, fd, legacy=False):
    boundary = path.parent.parent if legacy else path.parent
    with _walk(path, boundary, store=legacy, harbor=not legacy) as (current, _, _):
        if not os.path.sameopenfile(current, fd):
            raise MenuError()


def _menus(state, committed):
    if not state['menus']:
        return
    with menu_files.applications() as folder:
        for step in reversed(state['menus']):
            name = desktop_name(step['name'])
            tmp = step['temporary']
            if (not re.fullmatch(r'\.dylathleen-menu-[a-f0-9]{32}', tmp)
                    or step['folder'] != str(directories()[0])):
                raise MenuError()
            keep, discard = step['before'], step['after']
            if committed:
                keep, discard = discard, keep
            current = menu_files.read_at(folder, name)[0]
            other = menu_files.read_at(folder, tmp)[0]
            if not committed and current == discard and other == keep:
                menu_files._rename(folder, tmp, name, exchange=True)
                current = menu_files.read_at(folder, name)[0]
                other = menu_files.read_at(folder, tmp)[0]
            if current != keep or (other and other != discard):
                raise menu_files.FileConflict()
            if other:
                os.unlink(tmp, dir_fd=folder)
        os.fsync(folder)


def _retire(fd, records, path):
    # A pinned launcher or external edit may still depend on the old copy.
    for name, stamp in records.items():
        if not (_WINDOW.fullmatch(name) or _PNG.fullmatch(name) or name == _INDEX):
            raise MenuError()
        if menu_files.read_at(fd, name, max(MAX_LOCAL_BYTES, _INDEX_LIMIT))[0] != stamp:
            continue
        if _PNG.fullmatch(name):
            try:
                _prune(fd, {}, IconChoice('file', name, name[:-4]), moved_from=path)
            except (OSError, ValueError):
                LOG.info('Keeping referenced or unverified copy %s', path / name)
        else:
            os.unlink(name, dir_fd=fd)
    os.fsync(fd)


def _empty_directories(path, fd):
    # Leaving a directory behind must not invalidate an otherwise complete move.
    try:
        with _walk(path.parent, path.parent, harbor=True) as (root, _, _):
            if not harbor.remove_empty(path, fd, root):
                # An unmarked icons/ may be empty even when siblings remain.
                if any(name != path.name for name in os.listdir(root)):
                    return path.parent
                return
            path = path.parent
            parent = os.open('..', os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root)
            try:
                harbor.remove_empty(path, root, parent)
            finally:
                os.close(parent)
    except OSError as error:
        if error.errno in (errno.ENOTEMPTY, errno.EEXIST):
            return path
        LOG.info('Keeping old Harbor directory %s', path, exc_info=True)


def _finish(lock, state, committed):
    _menus(state, committed)
    side = 'old' if committed else 'new'
    path = harbor.root({'harbor': state[side]}) / 'icons'
    remaining = None
    if state[side + '_id'] is not None:
        with IconChoices.open_at(path, write=True, legacy=committed and state['legacy']) as fd:
            if fd is not None and _identity(fd) == state[side + '_id']:
                _retire(fd, state[side + '_files'], path)
                if not (committed and state['legacy']):
                    remaining = _empty_directories(path, fd)
    os.unlink(harbor.JOURNAL, dir_fd=lock)
    os.fsync(lock)
    return remaining


def _recover(lock, config):
    try:
        state = json.loads(_read(lock, harbor.JOURNAL, _LIMIT))
    except FileNotFoundError:
        return
    committed = config.get('harbor') == state['new']
    if not committed and config.get('harbor') != state['previous']:
        raise MenuError()
    _finish(lock, state, committed)


def _relink(lock, state, choice, source, dest):
    item = choice.menu
    name = desktop_name(item['name'])
    if item['png'] != menu_files.png_stamp(source, choice):
        raise MenuError()
    with menu_files.applications() as folder:
        before, data = menu_files.verify(folder, name, item)
        managed = bool(item.get('managed'))
        entry = Entry.parse(directories()[0] / name, data, managed=managed)
        if entry.render(Path(state['old']) / 'icons' / choice.filename) != data:
            raise MenuError()
        extra = None
        if managed:
            with os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder), 'rb') as f:
                mark = menu_files.marker(f.fileno())
            if not mark or mark['identity'] != before or mark['token'] != item['revision']:
                raise MenuError()
            extra = dict(installation=mark['installation'], icons=mark['icons'])

        def begin(step):
            state['menus'].append(step)
            _record(lock, state)

        item['png'] = menu_files.png_stamp(dest, choice)
        content = entry.render(Path(state['new']) / 'icons' / choice.filename)
        menu_files.switch(folder, name, before, content, item, begin,
                          lambda: menu_files.png_stamp(dest, choice), extra=extra)


def _trusted(fd, name, limit):
    stamp, data = menu_files.read_at(fd, name, limit)
    if stamp and stamp[3] & 0o022:
        raise MenuError()
    return stamp, data


def _personal(fd, name):
    if _PNG.fullmatch(name):
        try:
            stamp = _check_copy(fd, name, name[:-4])
            if stamp and not stamp[3] & 0o022 and decode(_read(fd, name, MAX_LOCAL_BYTES)) is not None:
                return stamp
        except (OSError, ValueError):
            pass


def _copy(lock, state, source, dest, index):
    old, new = state['old_files'], state['new_files']
    # Reset/replacement can leave immutable PNGs behind, including copies used
    # by pinned launchers. Reuse verified pixels only, never merge indexes.
    existing = {}
    for name in os.listdir(dest):
        stamp = _personal(dest, name)
        if not stamp:
            raise FileExistsError(str(Path(state['new']) / 'icons' / name))
        existing[name] = stamp
    choices = [IconChoice(**record) for record in index.values()]
    if source is not None:
        stamp, _ = _trusted(source, _INDEX, _INDEX_LIMIT)
        if stamp:
            old[_INDEX] = stamp
        for name in os.listdir(source):
            if name.startswith('.menu-conflict-'):
                raise MenuError()
            personal = _personal(source, name)
            if personal:
                old[name] = personal
            elif _WINDOW.fullmatch(name):
                stamp, data = _trusted(source, name, 65536)
                row = json.loads(data)
                if (journal(row['key']) != name or row['root'] not in {str(p) for p in themes()}
                        or not set(row['files']).issubset(SIZES)):
                    raise MenuError()
                old[name] = stamp
    for choice in choices:
        name = choice.filename
        if name not in old:
            raise MenuError()

    def prepared(name, stamp):
        # Record the inode before making it visible under its final name.
        new[name] = stamp
        _record(lock, state)

    for name, stamp in old.items():
        if name == _INDEX:
            continue
        current, data = _trusted(source, name, MAX_LOCAL_BYTES)
        if current != stamp:
            raise MenuError()
        if name not in existing:
            _write(dest, name, data, prepared=prepared)
        copied, check = menu_files.read_at(dest, name, MAX_LOCAL_BYTES)
        if check != data or copied != existing.get(name, new.get(name)):
            raise MenuError()
        if _PNG.fullmatch(name) and _check_copy(dest, name, name[:-4]) != copied:
            raise MenuError()
    os.fsync(dest)
    _record(lock, state)
    for choice in choices:
        if choice.menu:
            _relink(lock, state, choice, source, dest)
    data = json.dumps(index, sort_keys=True).encode()
    if len(data) > _INDEX_LIMIT:
        raise ValueError('Icon index too large')
    _write(dest, _INDEX, data, prepared=prepared)
    os.fsync(dest)
    if IconChoices._read_index(dest) != index:
        raise MenuError()


def _move(lock, manager, config, old, new, *, legacy=False):
    if old.is_relative_to(new) or new.is_relative_to(old):
        raise ValueError('Overlapping Harbor directories')
    state = dict(old=str(old), new=str(new), previous=config.get('harbor'), legacy=legacy,
                 old_files={}, new_files={}, menus=[])
    try:
        with IconChoices.open_at(old / 'icons', write=True, legacy=legacy) as source:
            if source is not None:
                _trusted(source, _INDEX, _INDEX_LIMIT)
            index = IconChoices()._index(source)
            with IconChoices.open_at(new / 'icons', create=True, moving=True, write=True, blocking=False) as dest:
                state.update(old_id=_identity(source) if source is not None else None, new_id=_identity(dest))
                _copy(lock, state, source, dest, index)
                if source is not None:
                    _verify_path(old / 'icons', source, legacy)
                _verify_path(new / 'icons', dest)
                for name, stamp in state['old_files'].items():
                    if _trusted(source, name, max(MAX_LOCAL_BYTES, _INDEX_LIMIT))[0] != stamp:
                        raise MenuError()
                manager.save_config(dict(config, harbor=str(new)))
                os.fsync(lock)
    except Exception:
        if 'new_id' in state:
            _recover(lock, manager.get_config())
        raise
    return _finish(lock, state, True)


def save(manager, config, shown, value):
    target = harbor.root({'harbor': str(Path(value).expanduser())})
    with harbor.guard(move=True) as lock:
        current = manager.get_config()
        _recover(lock, current)
        if harbor.root(current) != shown or config.get('harbor') != current.get('harbor'):
            raise ValueError('Harbor changed')
        if target != shown:
            return _move(lock, manager, config, shown, target)
        else:
            manager.save_config(config)


def prepare(manager):
    """Run once in the GUI. A failed legacy import never becomes a second active store."""
    with harbor.guard(move=True) as lock:
        config = manager.get_config()
        _recover(lock, config)
        if config.get('harbor') is not None:
            return
        old, new = get_profile().data_dir, harbor.root({})
        if not os.path.lexists(old / 'icons') or old == new:
            return
        try:
            _move(lock, manager, config, old, new, legacy=True)
            return True
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
            if not os.path.lexists(Path(manager.file_path).parent / harbor.JOURNAL):
                manager.save_config(dict(config, harbor=str(new)))
            raise
