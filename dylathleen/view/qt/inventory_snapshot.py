"""Last installed inventory for display only. Never deserialize package objects."""
import json
import logging

from PyQt5.QtCore import QModelIndex, Qt, QSaveFile, QIODevice, QFileDevice, QTimer
from PyQt5.QtGui import QFontMetrics

from dylathleen.view.qt.package_table_delegate import PackageTableDelegate
from dylathleen.view.qt.package_table_model import PackageColumn, PackageTableModel

from dylathleen.api.abstract.controller import InventoryState
from dylathleen.view.core.profile import get_profile
from dylathleen.view.qt.apps_table import PackageTableLayout
from dylathleen.view.qt.inspector import NAMES

MAX_BYTES = 8 * 1024 * 1024


def snapshot_path():
    return get_profile().cache_dir / 'installed-v1.json'


def save_inventory(result):
    # Missing update information does not invalidate a complete installed list.
    if result.get('requested') or result['installed'] is None:
        return
    states = set(result.get('states', {}).values()) - {InventoryState.UNAVAILABLE}
    if not states or not states <= {InventoryState.CHECKED, InventoryState.UNCHECKED}:
        return
    _write_rows([[pkg.get_display_name().strip()[:256], str(pkg.version or '?')[:256], pkg.get_type()]
                 for pkg in result['installed'] if pkg.installed and pkg.is_application()])


def _write_rows(rows):
    path = snapshot_path()
    try:
        content = json.dumps(rows, ensure_ascii=False).encode()
        if len(content) > MAX_BYTES:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        stream = QSaveFile(str(path))
        if not (stream.open(QIODevice.WriteOnly) and
                stream.setPermissions(QFileDevice.ReadOwner | QFileDevice.WriteOwner) and
                stream.write(content) == len(content) and stream.commit()):
            raise OSError(stream.errorString())
    except (OSError, ValueError):
        logging.getLogger(__name__).warning('Cannot save installed inventory', exc_info=True)


def read_inventory(path):
    try:
        with path.open('rb') as stream:
            content = stream.read(MAX_BYTES + 1)
        if len(content) > MAX_BYTES:
            return None
        rows = json.loads(content)
        if not isinstance(rows, list) or not all(
                isinstance(row, list) and len(row) == 3 and
                all(isinstance(value, str) and len(value) <= 256 for value in row)
                and row[2] in NAMES for row in rows):
            return None
        return rows
    except (OSError, ValueError, RecursionError):
        return None


def load_inventory(enabled, *, prune=False):
    rows = read_inventory(snapshot_path()) or []
    selected = [row for row in rows if row[2] in enabled]
    if prune and len(selected) != len(rows):
        _write_rows(selected)
    return [(name, version, NAMES[key]) for name, version, key in selected]


class SnapshotModel(PackageTableModel):
    """Share headers, but expose no PackageRole, editors or executable objects."""
    def __init__(self, rows, i18n, parent):
        super().__init__(i18n, parent)
        self.rows = rows

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def flags(self, index):
        return Qt.NoItemFlags

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return
        name, version, backend = self.rows[index.row()]
        if role == Qt.DisplayRole:
            return {PackageColumn.NAME: name, PackageColumn.VERSION: version}.get(index.column())
        if role == Qt.UserRole and index.column() == PackageColumn.INSTALLED:
            return True
        if role == Qt.UserRole and index.column() == PackageColumn.TYPE:
            return backend


class SnapshotDelegate(PackageTableDelegate):
    def paint(self, painter, option, index):
        super().paint(painter, option, index)
        if index.column() == PackageColumn.TYPE:
            self.parent().icons[index.data(Qt.UserRole)].paint(painter, option.rect, Qt.AlignCenter)


class SnapshotTable(PackageTableLayout):
    def __init__(self, rows, table, saved, limit):
        super().__init__()
        self.setModel(SnapshotModel(rows, table.i18n, self))
        self.configure_grid()
        self.colors = table.colors
        self.icons = {NAMES[key]: icon for key, icon in table.cache_type_icon.items() if key in NAMES}
        self.setItemDelegate(SnapshotDelegate(self))
        self.setFocusPolicy(Qt.NoFocus)
        self.setSelectionMode(self.NoSelection)
        self.setEditTriggers(self.NoEditTriggers)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setDisabled(True)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._page_capacity = min(limit, len(rows)) if limit > 0 else len(rows)
        saved = saved if isinstance(saved, dict) else {}
        context = saved.get('context')
        if not isinstance(context, list) or context[:2] != [table.i18n.current_key, table.font().toString()]:
            saved = {}

        def dimension(value, fallback):
            return value if type(value) is int and 0 < value <= 4096 else fallback

        self.verticalHeader().setDefaultSectionSize(dimension(saved.get('height'), 38))
        self.setColumnHidden(PackageColumn.UPDATES, saved.get('updates') is not True)
        minimums = {col: 24 for col in PackageColumn}
        minimums.update(self.FIXED_COLUMNS)
        preferred = dict(minimums)
        metrics = QFontMetrics(table.font())
        for col, field in ((PackageColumn.NAME, 0), (PackageColumn.VERSION, 1)):
            preferred[col] = max(metrics.horizontalAdvance(row[field]) for row in rows) + 14
        for key, target in (('minimums', minimums), ('preferred', preferred)):
            sizes = saved.get(key)
            if isinstance(sizes, dict):
                for col in PackageColumn:
                    if col not in self.FIXED_COLUMNS:
                        target[col] = dimension(sizes.get(col.name), target[col])
        self._column_hints = minimums, preferred
        self.set_mode(table.row_actions_visible())

    def uses_cell_widget(self, index):
        return False

    def set_mode(self, actions):
        for column in self.ROW_ACTION_COLUMNS:
            self.setColumnHidden(column, not actions)
        QTimer.singleShot(0, self.fit_grid)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit_grid()
