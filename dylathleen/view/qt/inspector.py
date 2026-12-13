"""Read-only details for the visible selection and shortcuts to the installed inventory."""
from datetime import datetime
from pathlib import Path

from PyQt5.QtCore import Qt, QSize, QPointF, pyqtSignal
from PyQt5.QtGui import QIcon, QPainter, QPixmap, QTextLayout, QTextOption
from PyQt5.QtWidgets import QGridLayout, QHBoxLayout, QLabel, QPushButton, QScrollArea, QSizePolicy, QVBoxLayout, QWidget

from dylathleen.api.abstract.controller import InventoryState
from dylathleen.commons.html import description_text
from dylathleen.gems.appimage.model import AppImage
from dylathleen.gems.bin.model import BinApplication
from dylathleen.gems.debget.model import DebGetApplication
from dylathleen.gems.flatpak.model import FlatpakApplication
from dylathleen.gems.snap.model import SnapApplication
from dylathleen.view.core.profile import get_profile
from dylathleen.view.qt.package_list import ALL_PACKAGE_TYPES, summarize_packages
from dylathleen.view.qt.package_type_list import BACKEND_GLYPHS, package_type_icon
from dylathleen.view.qt.view_model import PackageViewStatus
from dylathleen.view.util import resource


BACKENDS = {FlatpakApplication: 'flatpak', SnapApplication: 'snap', AppImage: 'AppImage',
            DebGetApplication: 'debget', BinApplication: 'bin'}
NAMES = {'flatpak': 'Flatpak', 'snap': 'Snap', 'AppImage': 'AppImage', 'debget': 'deb-get', 'bin': 'bin'}


class InventorySummary:
    def __init__(self):
        self.states = {}
        self.last_check = None
        self.counts = {}
        self.installed_models = {}

    def record(self, result):
        requested = result.get('requested')
        states = result.get('states', {})
        if not requested:
            self.states.clear()
        for cls in requested or BACKENDS:
            if cls in BACKENDS:
                state = states.get(cls)
                if state is None:
                    if result['installed'] is None:
                        state = InventoryState.FAILED
                    elif states:
                        state = InventoryState.UNAVAILABLE
                    else:
                        state = InventoryState.UNCHECKED
                self.states[BACKENDS[cls]] = state
        active = set(self.states.values()) - {InventoryState.UNAVAILABLE}
        if not requested and active == {InventoryState.CHECKED}:
            self.last_check = datetime.now()

    def recount(self, packages):
        self.installed_models = {row.key: row.model for row in packages}
        groups = {name: [] for name in BACKEND_GLYPHS}
        for row in packages:
            groups.setdefault(row.model.get_type(), []).append(row)
        self.counts = {name: summarize_packages(rows) for name, rows in groups.items()}

    def count(self, backend, key):
        names = BACKEND_GLYPHS if backend == ALL_PACKAGE_TYPES else (backend,)
        # The installed shortcut selects applications. Updates also cover runtimes.
        metric = 'apps_count' if key == 'installed' else 'updates'
        total = 0
        complete = True
        for name in names:
            value = self.counts.get(name, {}).get(metric, 0)
            state = self.states.get(name)
            if backend == ALL_PACKAGE_TYPES and state == InventoryState.UNAVAILABLE and not value:
                continue
            total += value
            known = state == InventoryState.CHECKED or (key == 'installed' and state == InventoryState.UNCHECKED)
            complete &= known
        if complete and (total or any(self.states.get(n) not in (None, InventoryState.UNAVAILABLE) for n in names)):
            return str(total)
        return f'{total} ?' if total else '—'


class WrappedLabel(QLabel):
    """Measure and paint using the same fallback for long words, hashes and paths."""

    def __init__(self, value, role='body'):
        super().__init__(str(value))
        self.setTextFormat(Qt.PlainText)
        self.setProperty('detail', role)
        self.setWordWrap(True)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)

    def minimumSizeHint(self):
        return QSize(0, self.fontMetrics().height())

    def _lines(self, width):
        text = QTextLayout(self.text().replace('\n', '\u2028'), self.font())
        options = QTextOption()
        options.setWrapMode(QTextOption.WrapAnywhere if self.objectName() == 'inspector_version'
                            else QTextOption.WrapAtWordBoundaryOrAnywhere)
        text.setTextOption(options)
        height = 0
        text.beginLayout()
        while True:
            line = text.createLine()
            if not line.isValid():
                break
            line.setLineWidth(max(1, width))
            line.setPosition(QPointF(0, height))
            height += line.height()
        text.endLayout()
        return text, int(height + 1)

    def heightForWidth(self, width):
        return self._lines(width)[1]

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setPen(self.palette().windowText().color())
        self._lines(self.width())[0].draw(painter, QPointF())


class PackageInspector(QScrollArea):
    WIDTH = 320
    shortcut = pyqtSignal(str, bool)

    def __init__(self, table, i18n):
        super().__init__()
        self.setObjectName('inspector')
        self.setFixedWidth(self.WIDTH)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Ignored)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setWidgetResizable(True)
        self.table = table
        self.i18n = i18n
        self.summary = InventorySummary()
        self.active = None
        self.hide()

    def render(self, force=False):
        if self.isHidden():
            return
        row = self.table.active_package()
        if not force and self.widget() and row is self.active:
            return
        scroll = self.verticalScrollBar().value() if row is self.active else 0
        self.active = row
        old = self.takeWidget()
        if old:
            old.hide()
            old.deleteLater()
        body = QWidget()
        body.setObjectName('inspector_body')
        layout = QVBoxLayout(body)
        layout.setContentsMargins(15, 18, 15, 16)
        layout.setSpacing(7)
        if row is None:
            self._overview(layout)
        else:
            self._card(layout, row)
        layout.addStretch(1)
        self.setWidget(body)
        body.show()
        self.verticalScrollBar().setValue(scroll)

    def _header(self, layout, icon, title, subtitle):
        header = QHBoxLayout()
        header.setSpacing(12)
        image = QLabel()
        image.setFixedSize(80, 80)
        image.setAlignment(Qt.AlignCenter)
        pixmap = icon.pixmap(self.window().windowHandle(), QSize(80, 80))
        if pixmap.isNull():
            pixmap = self.table.placeholder_icon.pixmap(QSize(80, 80))
        image.setPixmap(pixmap)
        header.addWidget(image, 0, Qt.AlignTop)
        text = QVBoxLayout()
        text.setSpacing(4)
        text.addStretch()
        text.addWidget(WrappedLabel(title, 'title'))
        text.addWidget(WrappedLabel(subtitle, 'caption'))
        header.addLayout(text, 1)
        layout.addLayout(header)
        layout.addSpacing(8)
        return text

    def _overview(self, layout):
        profile = get_profile()
        header = self._header(layout, QIcon(resource.get_path('img/logo.svg')), profile.title.removesuffix(' Preview'),
                              profile.version.replace('+preview', ' · Preview '))
        header.addStretch()
        grid = QGridLayout()
        grid.setHorizontalSpacing(5)
        grid.setVerticalSpacing(10)
        grid.setColumnStretch(0, 1)
        keys = ('installed', 'updates')
        for col, key in enumerate(keys, 1):
            label = QLabel(self.i18n[key].capitalize())
            label.setMinimumWidth(70)
            label.setAlignment(Qt.AlignCenter)
            label.setProperty('detail', 'column')
            grid.addWidget(label, 0, col, Qt.AlignCenter)
        for index, name in enumerate((ALL_PACKAGE_TYPES, *BACKEND_GLYPHS), 1):
            title = NAMES.get(name, self.i18n['inspector.total'])
            meta = QVBoxLayout()
            meta.setSpacing(1)
            line = QHBoxLayout()
            if name in BACKEND_GLYPHS:
                glyph = QLabel()
                glyph.setPixmap(package_type_icon(name, '').pixmap(16, 16))
                line.addWidget(glyph)
            line.addWidget(QLabel(title), 1)
            meta.addLayout(line)
            state = self.summary.states.get(name)
            if index > 1:
                status = self.i18n['inspector.' + (state.value if state else 'unknown')]
                meta.addWidget(WrappedLabel(status, 'caption'))
            grid.addLayout(meta, index, 0)
            for col, key in enumerate(keys, 1):
                value = self.summary.count(name, key)
                button = QPushButton(value)
                button.setObjectName(f'{name}_{key}')
                button.setProperty('counter', 'total' if index == 1 else 'backend')
                selection = self.i18n['inspector.apps'] if key == 'installed' else self.i18n[key]
                button.setAccessibleName(f'{title} · {selection} · {value}')
                button.setToolTip(self.i18n['inspector.uncertain'] if '?' in value else button.accessibleName())
                button.setEnabled(value != '—')
                button.setCursor(Qt.PointingHandCursor)
                button.clicked.connect(lambda _, backend=name, updates=col == 2: self.shortcut.emit(backend, updates))
                grid.addWidget(button, index, col)
        layout.addLayout(grid)
        stamp = self.summary.last_check
        self._field(layout, self.i18n['inspector.last_check'],
                    stamp.strftime('%d.%m.%Y %H:%M') if stamp else self.i18n['inspector.unknown'],
                    self.i18n['inspector.check_scope'])
        if any(state != InventoryState.CHECKED for state in self.summary.states.values()) or not stamp:
            layout.addWidget(WrappedLabel(self.i18n['inspector.uncertain'], 'caption'))

    @staticmethod
    def _field(layout, label, value, tooltip=None):
        if value:
            layout.addSpacing(5)
            for item in (WrappedLabel(label, 'caption'), WrappedLabel(value)):
                if tooltip:
                    item.setToolTip(tooltip)
                layout.addWidget(item)

    def _card(self, layout, row):
        model = row.model
        tr = self.i18n
        backend = model.get_type()
        header = self._header(layout, self.table.application_icon(row), model.get_display_name() or model.name,
                              tr['installed' if model.installed else 'not_installed'].capitalize())
        line = QHBoxLayout()
        glyph = QLabel()
        glyph.setPixmap(package_type_icon(backend, model.get_type_icon_path()).pixmap(16, 16))
        line.addWidget(glyph)
        label = NAMES.get(backend, row.get_type_label())
        if model.installed:
            scope = getattr(model, 'installation', None) or getattr(model, 'scope', None)
            scope = scope or ('user' if backend == 'AppImage' else 'system')
            label += ' · ' + tr['launcher.' + scope]
        line.addWidget(WrappedLabel(label, 'caption'), 1)
        header.addLayout(line)
        header.addStretch()
        self._versions(layout, row)
        if row.status == PackageViewStatus.LOADING:
            layout.addWidget(WrappedLabel(tr['screenshots.image.loading'] + '…', 'caption'))
        publisher = model.get_publisher()
        source = getattr(model, 'source', None)
        site = getattr(model, 'website', None) or getattr(model, 'source_page', None)
        path = None
        if isinstance(model, FlatpakApplication):
            source = model.origin
        elif isinstance(model, AppImage):
            source = model.update_source.location if model.update_source else model.repository or source
            path = model.local_file_path or model.install_dir
        elif isinstance(model, BinApplication):
            path = model.path
        elif isinstance(model, DebGetApplication):
            source = model.method
            if model.recipe:
                site = model.recipe.fields.get('WEBSITE')
                source = model.recipe.release_repository or source
        elif isinstance(model, SnapApplication):
            source = model.tracking or model.channel
        if publisher and publisher != source:
            self._field(layout, tr['publisher'].capitalize(), publisher)
        self._field(layout, tr['source'].capitalize(), source)
        if model.description:
            self._field(layout, tr['description'].capitalize(), description_text(model.description))
        identifier = model.id or getattr(model, 'install_id', None) or getattr(model, 'catalogue_id', None)
        self._field(layout, tr['inspector.id'], identifier)
        self._field(layout, tr['inspector.site'], site)
        self._field(layout, tr['inspector.path'], path)
        if isinstance(model, FlatpakApplication):
            self._field(layout, 'Ref', model.ref or model.branch)
            self._field(layout, 'Runtime', model.required_runtime)
            if model.runtime:
                apps = (tr['flatpak.runtime.unknown'] if model.runtime_apps is None
                        else tr['flatpak.runtime.apps'].format(len(model.runtime_apps)))
                layout.addWidget(WrappedLabel(apps))
                if model.pin_rules is None:
                    layout.addWidget(WrappedLabel(tr['flatpak.pin.unknown']))
                elif not model.pin_rules:
                    layout.addWidget(WrappedLabel(tr['flatpak.pin.inactive']))
            if model.runtime and model.pin_rules:
                self._field(layout, tr['flatpak.pin.active'], '\n'.join(model.pin_rules))
            if model.target_commit or model.commit:
                self._field(layout, 'Commit', ' → '.join(filter(None, (model.commit, model.target_commit))))
        elif isinstance(model, SnapApplication) and model.rev:
            self._field(layout, tr['inspector.revision'], ' → '.join(str(v) for v in (model.rev, model.target_revision) if v))
        # Space for the later actions view. Keep the existing table menus in charge.
        layout.addSpacing(36)

    def _versions(self, layout, row):
        model = row.model
        tr = self.i18n
        version, target = model.version, model.latest_version
        if not model.installed:
            if target or version:
                self._version(layout, tr['inspector.available'], target or version)
            return
        state = self.summary.states.get(model.get_type())
        ignored = model.is_update_ignored()
        problem = model.get_update_check_message()
        uncertain = (problem or ignored or getattr(model, 'update_error', None) or getattr(model, 'pinned', False)
                     or getattr(model, 'update_unverified', False) or row.status == PackageViewStatus.LOADING
                     or state in (InventoryState.FAILED, InventoryState.INCOMPLETE, InventoryState.UNAVAILABLE))
        if model.update and not uncertain:
            role, icon = 'outdated', 'circle-arrow-up'
        elif (not uncertain and version and state == InventoryState.CHECKED
              and self.summary.installed_models.get(row.key) is model):
            role, icon = 'current', 'circle-check'
        else:
            role, icon = 'uncertain', 'circle-help'
        self._version(layout, tr['version'].capitalize(), version or '—', role, icon)
        if model.update:
            available = tr['inspector.build'] if target and target == version else target or tr['inspector.unknown']
            self._version(layout, tr['inspector.available'], available,
                          'current' if role == 'outdated' and target else 'body')
        if ignored or problem:
            layout.addWidget(WrappedLabel(problem or tr['version.updates_ignored'], 'caption'))

    def _version(self, layout, caption, value, role='body', icon=None):
        line = QHBoxLayout()
        line.setSpacing(6)
        label = QLabel(caption)
        label.setProperty('detail', 'caption')
        version = WrappedLabel(value, role)
        version.setObjectName('inspector_version')
        if self.fontMetrics().horizontalAdvance(caption + str(value)) > 218:
            layout.addWidget(label)
        else:
            line.addWidget(label, 0, Qt.AlignTop)
        if icon:
            tip = self.i18n['inspector.unverified' if role == 'uncertain' else 'inspector.' + role]
            version.setToolTip(tip)
            version.setAccessibleDescription(tip)
            glyph = QLabel()
            glyph.setToolTip(tip)
            svg = Path(resource.get_path(f'img/lucide/{icon}.svg')).read_text()
            svg = svg.replace('currentColor', self.colors[role]).replace('="24"', '="32"')
            pixmap = QPixmap()
            pixmap.loadFromData(svg.encode(), 'SVG')
            pixmap.setDevicePixelRatio(2)
            glyph.setPixmap(pixmap)
            line.addWidget(glyph, 0, Qt.AlignTop)
        line.addWidget(version, 1)
        layout.addLayout(line)
