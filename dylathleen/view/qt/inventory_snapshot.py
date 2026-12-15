"""Last installed inventory for display only. Never deserialize package objects."""
import json
import logging

from PyQt5.QtCore import QAbstractTableModel, QModelIndex, Qt, QSaveFile, QIODevice, QFileDevice
from PyQt5.QtWidgets import QHeaderView, QTableView

from dylathleen.api.abstract.controller import InventoryState
from dylathleen.view.core.profile import get_profile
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


class SnapshotModel(QAbstractTableModel):
    def __init__(self, rows, i18n, parent):
        super().__init__(parent)
        self.rows = rows
        self.headers = [i18n[key].capitalize() for key in ('name', 'version', 'type')]

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.headers)

    def flags(self, index):
        return Qt.NoItemFlags

    def data(self, index, role=Qt.DisplayRole):
        if index.isValid() and role == Qt.DisplayRole:
            return self.rows[index.row()][index.column()]

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole and 0 <= section < len(self.headers):
            return self.headers[section]


class SnapshotTable(QTableView):
    def __init__(self, rows, i18n):
        super().__init__()
        self.setModel(SnapshotModel(rows, i18n, self))
        self.setFocusPolicy(Qt.NoFocus)
        self.setSelectionMode(self.NoSelection)
        self.setEditTriggers(self.NoEditTriggers)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setDisabled(True)
        self.setAlternatingRowColors(True)
        self.setShowGrid(False)
        self.verticalHeader().hide()
        self.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.horizontalHeader().setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
