"""Coordinate a personal icon choice with the optional, reversible applications menu entry."""
from contextlib import nullcontext
from dataclasses import asdict, replace
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from dylathleen.commons import menu_files
from dylathleen.commons.menu_entries import desktop_name, directories, ExternalEdit, MenuError, read_source, source_for


def installation_lock(model, linked):
    if linked and model.get_type() == 'AppImage':
        from dylathleen.gems.appimage import menu
        return menu.lock(model)
    return nullcontext()


def status(choice):
    """Report changed sources on reopening. Approval is bound to the reviewed revision."""
    item = choice.menu
    if not item:
        return
    try:
        with menu_files.applications() as fd:
            menu_files.verify(fd, desktop_name(item['name']), item)
        if not item.get('managed'):
            path = Path(item['source'])
            if not any(path.is_relative_to(folder) for folder in directories()[1:]):
                return 'conflict'
            current = sha256(read_source(path)).hexdigest()
            if current != item['digest']:
                return current
    except (OSError, ValueError, KeyError, TypeError):
        return 'conflict'


def managed_overlays(choices):
    """Keep package detection and saved launch profiles on their original host entries."""
    result = set()
    try:
        with choices._directory() as fd:
            for record in choices._index(fd).values():
                try:
                    item = record.get('menu')
                    if item and not item.get('managed'):
                        with menu_files.applications() as folder:
                            name = desktop_name(item['name'])
                            menu_files.verify(folder, name, item)
                            result.add(directories()[0] / name)
                except (OSError, ValueError, TypeError, KeyError, AttributeError):
                    continue
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        pass
    return result


def change(store, fd, index, key, model, old, choice, enabled, approved, managed):
    previous = old.menu if old else None
    if previous and previous.get('managed', False) != (managed is not None):
        raise MenuError()
    item = None
    if enabled:
        png = menu_files.png_stamp(fd, choice)
        icon = store.directory / choice.filename
        item = dict(revision=uuid4().hex, png=png)
    if previous:
        name = desktop_name(previous['name'])
    elif managed:
        name = desktop_name(managed.name)
    else:
        name, entry = source_for(model)
    with menu_files.applications(create=not previous and not managed) as folder:
        before = None
        extra = None
        if previous:
            try:
                before, _ = menu_files.verify(folder, name, previous)
            except MenuError as error:
                raise ExternalEdit() from error
        if managed:
            if name != managed.name:
                raise MenuError()
            before, stock = managed.original(folder, previous)
            content = stock.data
            if enabled:
                item.update(name=name, managed=True)
                content, extra = managed.render(stock, icon)
        elif enabled:
            if previous:
                _, entry = source_for(model, previous)
                if (entry.digest != previous['digest'] or str(entry.path) != previous['source']):
                    if approved != entry.digest or str(entry.path) != previous['source']:
                        raise MenuError('changed')
            item.update(name=name, source=str(entry.path), digest=entry.digest)
            content = entry.render(icon)
        else:
            content = None

        def check():
            if enabled:
                if menu_files.png_stamp(fd, choice) != png:
                    raise MenuError()
                if not managed and (name, entry) != source_for(model, previous):
                    raise MenuError('changed')
            if previous:
                menu_files.verify(folder, name, previous)

        def begin(transaction):
            updated = asdict(replace(choice, menu=item)) if choice else None
            transaction.update(key=key, choice=updated)
            index['_menu_pending'] = transaction
            store._publish(fd, index)

        menu_files.switch(folder, name, before, content, item, begin, check, extra=extra)
        menu_files.recover(index)
        store._publish(fd, index)
    return replace(choice, menu=item) if choice else None
