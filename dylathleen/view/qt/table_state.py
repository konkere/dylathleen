"""Private Preview state for the installed package table."""
from hashlib import sha256
import json

from dylathleen.view.qt.package_table_model import PackageColumn
from dylathleen.view.qt.view_model import package_view_key


SETTINGS_KEY = 'packages/table-v1'


def _token(row):
    # Only a stable, backend-qualified key can be matched after a restart.
    # Avoid writing local paths, package names or catalogue data to windows.ini.
    if row is None or package_view_key(row.model) != row.key:
        return None
    kind, identity = row.key
    value = (kind.__module__, kind.__qualname__, identity)
    return sha256(repr(value).encode('utf-8')).hexdigest()


def save_table_state(settings, table):
    if settings is None or not table.model().rowCount():
        return
    active = table.active_package()
    state = {
        'active': _token(active),
        'column': PackageColumn(table.currentIndex().column()).name if active is not None else None,
        'top': _token(table.model().package_at(table.rowAt(0))),
        'widths': table.column_preferences(),
    }
    settings.setValue(SETTINGS_KEY, json.dumps(state))
    settings.sync()


def load_table_state(settings):
    if settings is None:
        return {}
    try:
        state = json.loads(settings.value(SETTINGS_KEY, '{}'))
    except (TypeError, ValueError):
        return {}
    return state if isinstance(state, dict) else {}


def restored_position(state, rows):
    """Match only unambiguous rows. Never select by name or stale row number."""
    active = state.get('active')
    top = state.get('top')
    if not active and not top:
        return None, None
    selected, anchors = [], []
    for index, row in enumerate(rows):
        token = _token(row)
        if token and token == active:
            selected.append(index)
        if token and token == top:
            anchors.append(index)
    return (selected[0] if len(selected) == 1 else None,
            anchors[0] if len(anchors) == 1 else None)
