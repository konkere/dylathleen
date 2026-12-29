"""Presentation order for a complete filtered package list."""
import re
from typing import NamedTuple

from dylathleen.commons.html import strip_html
from dylathleen.view.qt.package_table_model import PackageColumn as Column
from dylathleen.view.qt.view_model import PackageView


FIELDS = {
    Column.NAME: (Column.NAME, Column.VERSION, Column.DESCRIPTION, Column.PUBLISHER),
    Column.VERSION: (Column.VERSION, Column.NAME, Column.DESCRIPTION, Column.PUBLISHER),
    Column.DESCRIPTION: (Column.DESCRIPTION, Column.NAME, Column.VERSION, Column.PUBLISHER),
    Column.PUBLISHER: (Column.PUBLISHER, Column.NAME, Column.VERSION, Column.DESCRIPTION),
    Column.TYPE: (Column.TYPE, Column.NAME, Column.VERSION, Column.PUBLISHER),
    Column.UPDATES: (Column.UPDATES, Column.NAME, Column.VERSION, Column.PUBLISHER),
}


class PackageSort(NamedTuple):
    column: Column = Column.NAME
    descending: bool = False

    @classmethod
    def load(cls, settings):
        if settings is not None:
            column = Column.__members__.get(str(settings.value('packages/sort')))
            if column in FIELDS:
                return cls(column, settings.value('packages/order') == 'desc')
        return cls()

    def save(self, settings):
        if settings is not None:
            settings.setValue('packages/sort', self.column.name)
            settings.setValue('packages/order', 'desc' if self.descending else 'asc')
            settings.sync()


def _natural(value):
    # Compare decimal runs by magnitude without converting unbounded metadata to int.
    parts = []
    for token in re.findall(r'[0-9]+|[^0-9]+', str(value or '').strip().casefold()):
        if token[0] in '0123456789':
            digits = token.lstrip('0')
            parts.append((0, len(digits), digits))
        else:
            parts.append((1, token.replace('ё', 'е\uffff')))
    return not parts, parts


def _field(row, column):
    model = row.model
    if column == Column.NAME:
        return _natural(row.application_name)
    if column == Column.VERSION:
        return _natural(model.version)
    if column == Column.DESCRIPTION:
        return _natural(strip_html(model.description or ''))
    if column == Column.PUBLISHER:
        return _natural(model.get_publisher())
    if column == Column.TYPE:
        return _natural(row.get_type_label())
    return False, bool(model.update)


def _identity(row):
    # Optional scope, branch and origin fields may contain both None and strings.
    kind, identity = row.key
    return kind.__module__, kind.__qualname__, repr(identity)


def _rank(row, query):
    model = row.model
    # Flatpak's raw name may be the developer, even for an exact match.
    name = row.application_name if model.get_type() == 'flatpak' else (model.get_display_name() or '').strip()
    name = name.casefold()
    if name == query:
        return 0
    if name.startswith(query):
        return 1
    if query in name:
        return 2
    if query in str(model.id or '').casefold():
        return 3
    if query in (model.get_publisher() or '').casefold():
        return 4
    if query in strip_html(model.description or '').casefold():
        return 5
    return 6  # Other matches supplied by the backend.


def ordered_packages(rows: list[PackageView], order: PackageSort | None, query: str = '') -> list[PackageView]:
    if order is None:
        query = query.strip().casefold()
        return sorted(rows, key=lambda row: (_rank(row, query), _field(row, Column.NAME), _identity(row)))

    primary, *secondary = FIELDS[order.column]
    # Stable passes keep tie breakers ascending, even for a descending primary.
    result = sorted(rows, key=lambda row: (tuple(_field(row, col) for col in secondary), _identity(row)))

    def primary_key(row):
        missing, value = _field(row, primary)
        return missing != order.descending, value

    result.sort(key=primary_key, reverse=order.descending)
    return result
