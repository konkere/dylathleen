"""Enumerate the current icon theme off the GUI thread. Render only visible cells."""
import configparser
import os
from html import escape
from pathlib import Path
from threading import Event
from typing import NamedTuple

from PyQt5.QtCore import QAbstractListModel, QModelIndex, QObject, QRunnable, QSize, Qt, QThreadPool, pyqtSignal
from PyQt5.QtGui import QIcon, QPixmap
from PyQt5.QtWidgets import QLabel, QLineEdit, QListView, QTabBar, QVBoxLayout, QWidget

from dylathleen.commons.desktop_entry import application_dirs
from dylathleen.view.qt.application_icons import FileIconCheck


CONTEXTS = ('applications', 'actions', 'devices', 'places', 'mimetypes', 'status', 'categories', 'emblems',
            'emotes', 'animations', 'international', 'filesystems', 'stock', 'ui', 'other')


class ThemeIcon(NamedTuple):
    path: str
    category: str


def _index(roots, name):
    for root in roots:
        path = root / name / 'index.theme'
        try:
            if path.is_file() and path.stat().st_size <= 1024 * 1024:
                parser = configparser.ConfigParser(interpolation=None, strict=False)
                parser.read(path, encoding='utf-8')
                if 'Icon Theme' in parser:
                    return parser
        except (OSError, configparser.Error, ValueError):
            continue
    return configparser.ConfigParser()


def theme_files(theme, fallback, paths, cancelled):
    roots = [Path(p) for p in paths if os.path.isabs(p)]
    if not roots:
        roots = [Path.home() / '.icons', *(p.parent / 'icons' for p in application_dirs())]
    pending = [theme or fallback or 'Adwaita']
    seen, files = set(), {}
    while pending and len(seen) < 64 and not cancelled.is_set():
        name = pending.pop(0)
        if name in seen or not name or Path(name).name != name or name == '..':
            continue
        seen.add(name)
        index = _index(roots, name)
        header = index['Icon Theme'] if 'Icon Theme' in index else {}
        parents = [v.strip() for v in header.get('Inherits', '').split(',')]
        pending[:0] = [v for v in parents if v and v not in seen]
        if len(seen) == 1:
            pending.extend((fallback, 'hicolor'))
        folders = (header.get('Directories', '') + ',' + header.get('ScaledDirectories', '')).split(',')
        # Prefer scalable and large variants when Qt has no platform theme (e.g. offscreen).
        folders = sorted(set(p.strip() for p in folders), key=lambda p: ('scalable' not in p, '256' not in p, p))
        for folder in folders:
            if not folder or Path(folder).is_absolute() or '..' in Path(folder).parts:
                continue
            context = index.get(folder, 'Context', fallback='').strip().casefold()
            if context == 'apps':
                context = 'applications'
            if context not in CONTEXTS:
                context = 'other'
            for root in roots:
                if cancelled.is_set():
                    return {}
                try:
                    with os.scandir(root / name / folder) as entries:
                        for entry in entries:
                            base, suffix = os.path.splitext(entry.name)
                            if (suffix.lower() in ('.png', '.svg', '.xpm') and base not in files
                                    and entry.is_file()):
                                # Keep the category of the winning file across sizes and inherited themes.
                                files[base] = ThemeIcon(entry.path, context)
                except (OSError, ValueError):
                    continue
    return files


class _Result(QObject):
    ready = pyqtSignal(object)


class _Scan(QRunnable):
    def __init__(self, result, cancelled):
        super().__init__()
        self.result = result
        self.cancelled = cancelled
        self.args = QIcon.themeName(), QIcon.fallbackThemeName(), QIcon.themeSearchPaths()

    def run(self):
        files = theme_files(*self.args, self.cancelled)
        if not self.cancelled.is_set():
            self.result.ready.emit(files)


class ThemeModel(QAbstractListModel):
    def __init__(self, parent, result, cancelled):
        super().__init__(parent)
        self.result = result
        self.cancelled = cancelled
        self.pending = set()
        self.checked = {}
        self.files = {}
        self.names = []
        self.visible = []
        self.rows = {}

    def filter(self, text, category):
        query = text.strip().casefold()
        self.beginResetModel()
        self.visible = [name for name in self.names if (not category or self.files[name].category == category)
                        and query in name.casefold()]
        self.rows = {name: i for i, name in enumerate(self.visible)}
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.visible)

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid() or index.row() >= len(self.visible):
            return
        name = self.visible[index.row()]
        if role == Qt.DisplayRole:
            return name
        if role == Qt.SizeHintRole:
            return self.parent().gridSize()
        if role == Qt.ToolTipRole:
            return escape(name)
        if role == Qt.DecorationRole:
            if name not in self.checked:
                if name not in self.pending:
                    self.pending.add(name)
                    self.result.request(name, self.files[name].path, self.cancelled)
                return
            return self.icon(name)

    def icon(self, name):
        if self.checked[name] is not None:
            return self.checked[name]
        icon = QIcon.fromTheme(name)
        return QIcon(self.files[name].path) if icon.isNull() else icon


class ThemePicker(QWidget):
    chosen = pyqtSignal(object, str)

    def __init__(self, i18n):
        super().__init__()
        self.cancelled = Event()
        self.result = _Result()
        self.result.ready.connect(self._ready, Qt.QueuedConnection)
        checks = FileIconCheck()
        checks.checked.connect(self._checked, Qt.QueuedConnection)
        self.started = False
        self.loaded = False
        self.waiting = None
        self.i18n = i18n
        self.categories = QTabBar()
        self.categories.setObjectName('icon_categories')
        self.categories.setAccessibleName(i18n['icons.context.categories'])
        self.categories.setExpanding(False)
        self.categories.setUsesScrollButtons(True)
        self.categories.setElideMode(Qt.ElideNone)
        self.categories.addTab(i18n['icons.context.all'])
        self.categories.currentChanged.connect(self._filter)
        self.search = QLineEdit()
        self.search.setPlaceholderText(i18n['icons.search'])
        self.search.setAccessibleName(i18n['icons.search'])
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)
        self.grid = QListView()
        self.grid.setObjectName('icon_grid')
        self.grid.setAccessibleName(i18n['icons.system'])
        self.grid.setViewMode(QListView.IconMode)
        self.grid.setMovement(QListView.Static)
        self.grid.setResizeMode(QListView.Adjust)
        self.grid.setUniformItemSizes(True)
        self.grid.setWordWrap(False)
        self.grid.setIconSize(QSize(32, 32))
        self.grid.setGridSize(QSize(112, 42 + self.fontMetrics().height()))
        self.grid.setMinimumHeight(self.grid.gridSize().height())
        self.grid.setVerticalScrollMode(QListView.ScrollPerPixel)
        self.grid.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.model = ThemeModel(self.grid, checks, self.cancelled)
        self.grid.setModel(self.model)
        self.grid.selectionModel().selectionChanged.connect(self._selected)
        self.message = QLabel(i18n['screenshots.image.loading'])
        self.message.setMinimumHeight(self.grid.gridSize().height())
        self.message.setAlignment(Qt.AlignCenter)
        self.grid.hide()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 4, 8, 4)
        layout.setSpacing(4)
        layout.addWidget(self.categories)
        layout.addWidget(self.search)
        layout.addWidget(self.message, 1)
        layout.addWidget(self.grid, 1)

    def sizeHint(self):
        return self.minimumSizeHint()

    def showEvent(self, event):
        super().showEvent(event)
        if not self.started:
            self.started = True
            QThreadPool.globalInstance().start(_Scan(self.result, self.cancelled))

    def _ready(self, files):
        self.loaded = True
        self.model.files = files
        self.model.names = sorted(files, key=str.casefold)
        present = {icon.category for icon in files.values()}
        for category in CONTEXTS:
            if category in present:
                tab = self.categories.addTab(self.i18n['icons.context.' + category])
                self.categories.setTabData(tab, category)
        self._filter()

    def _filter(self):
        if not self.loaded:
            return
        self.model.filter(self.search.text(), self.categories.tabData(self.categories.currentIndex()))
        present = bool(self.model.visible)
        self.grid.setVisible(present)
        self.message.setVisible(not present)
        self.message.setText(self.i18n['icons.empty'])

    def _selected(self, selected, deselected):
        if selected:
            index = selected.indexes()[0]
            icon = index.data(Qt.DecorationRole)
            self.waiting = index.data() if icon is None else None
            self.chosen.emit(icon, index.data())

    def clear_selection(self):
        self.waiting = None
        self.grid.clearSelection()

    def _checked(self, name, image):
        if self.cancelled.is_set():
            return
        self.model.pending.discard(name)
        self.model.checked[name] = None if image is None else QIcon(QPixmap.fromImage(image))
        # A filter change can move an item to another row or remove it completely.
        if name in self.model.rows:
            index = self.model.index(self.model.rows[name], 0)
            self.model.dataChanged.emit(index, index, [Qt.DecorationRole])
        if name == self.waiting:
            self.waiting = None
            self.chosen.emit(self.model.icon(name), name)
