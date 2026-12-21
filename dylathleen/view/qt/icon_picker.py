"""Edit a per-installation icon without modifying the package view until confirmation."""
from html import escape
from pathlib import Path
from threading import Event

from PyQt5.QtCore import QSize, Qt, QThreadPool, QTimer
from PyQt5.QtGui import QIcon, QPixmap
from PyQt5.QtWidgets import (QFileDialog, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QPushButton,
                             QSizePolicy, QTabWidget, QVBoxLayout, QWidget)

from dylathleen.commons.icon_choices import icon_key
from dylathleen.commons.icons import PREVIEW_SIDE
from dylathleen.view.qt.dialog import DialogButton, add_dialog_buttons
from dylathleen.view.qt.icon_candidates import CandidateResults, FindCandidates
from dylathleen.view.qt.icon_drop import DropResult, IconDropTarget, ReadDrop
from dylathleen.view.qt.icon_theme import ThemePicker
from dylathleen.view.qt.inspector import ICON_AREA, NAMES, WrappedLabel
from dylathleen.view.qt.pages import WorkspacePage
from dylathleen.view.qt.settings_form import FormLabel, FormPage


def _card():
    card = QWidget()
    card.setObjectName('preference')
    card.setAttribute(Qt.WA_StyledBackground)
    layout = QHBoxLayout(card)
    layout.setContentsMargins(14, 6, 14, 6)
    layout.setSpacing(14)
    return card


def _image(side, label):
    image = QLabel()
    image.setFixedSize(side, side)
    image.setAccessibleName(label)
    image.setAlignment(Qt.AlignCenter)
    return image


class IconPickerPage(WorkspacePage):
    def __init__(self, window, row, dropped=None):
        super().__init__(window)
        self.i18n = window.i18n
        self.row = row
        self.key = icon_key(row.model)
        self.icons = window.table_apps.icons
        self.automatic = row
        self.saving = False
        self.selection = None
        self.resetting = False
        self.generation = 0
        self.cancelled = Event()
        self.discovering = False
        self.results = None
        self.result = DropResult()
        self.result.loaded.connect(self._loaded, Qt.QueuedConnection)
        self.icons.changed.connect(self._updated)
        self.icons.choice_finished.connect(self._finished)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        self.form = FormPage(self.i18n['icons.change'], self.i18n)
        self.form.rows.setContentsMargins(14, 6, 14, 6)
        self.form.rows.setSpacing(6)
        layout.addWidget(self.form)
        self._header()
        self._sources()
        self._preview()
        self.form.rows.addStretch()
        self._buttons(layout)
        self._updated(row)
        if dropped is not None:
            self._drop(dropped)
        QTimer.singleShot(0, self._find)

    def _header(self):
        widget = _card()
        card = widget.layout()
        self.current = _image(ICON_AREA, self.i18n['table.packages.icon'])
        card.addWidget(self.current)
        info = QVBoxLayout()
        info.setAlignment(Qt.AlignVCenter)
        model = self.row.model
        title = [model.get_display_name() or self.row.name or model.id or '—',
                 NAMES.get(model.get_type(), self.row.get_type_label())]
        scope = getattr(model, 'installation', None)
        if scope in ('system', 'user'):
            title.append(self.i18n['launcher.' + scope])
        info.addWidget(FormLabel(' · '.join(title), 'field'))
        self.source = FormLabel('')
        self.path = FormLabel('', 'hint')
        info.addWidget(self.source)
        info.addWidget(self.path)
        card.addLayout(info, 1)
        self.form.rows.addWidget(widget)

    def _sources(self):
        self.tabs = QTabWidget()
        found = QWidget()
        stack = QVBoxLayout(found)
        stack.setContentsMargins(8, 5, 8, 5)
        layout = QHBoxLayout()
        stack.addLayout(layout)
        self.candidate = QPushButton(self.i18n['icons.pin'])
        self.candidate.setIconSize(QSize(32, 32))
        self.candidate.clicked.connect(self._pin)
        layout.addWidget(self.candidate)
        # A tab can be laid out at zero width before it is shown. Do not retain that
        # provisional wrapped height as a minimum for every other tab.
        self.origin = WrappedLabel('', 'hint')
        layout.addWidget(self.origin, 1, Qt.AlignVCenter)
        self.found = QListWidget()
        self.found.setObjectName('icon_results')
        self.found.setAccessibleName(self.i18n['icons.found'])
        self.found.setIconSize(QSize(32, 32))
        self.found.setMinimumHeight(42)
        self.found.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Ignored)
        self.found.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.found.setTextElideMode(Qt.ElideMiddle)
        self.found.itemSelectionChanged.connect(self._select_found)
        self.found.hide()
        stack.addWidget(self.found, 1)
        self.tabs.addTab(found, self.i18n['icons.found'])
        self.theme = ThemePicker(self.i18n)
        self.theme.chosen.connect(self._choose_theme)
        self.tabs.addTab(self.theme, self.i18n['icons.system'])
        self.target = IconDropTarget()
        self.target.setObjectName('icon_drop')
        self.target.setAttribute(Qt.WA_StyledBackground)
        file_layout = QHBoxLayout(self.target)
        self.browse = QPushButton(self.i18n['icons.browse'])
        self.browse.clicked.connect(self._browse)
        file_layout.addWidget(self.browse)
        file_layout.addWidget(WrappedLabel(self.i18n['icons.drop']), 1, Qt.AlignVCenter)
        self.target.dropped.connect(self._drop)
        self.tabs.addTab(self.target, self.i18n['icons.file'])
        self.tabs.currentChanged.connect(self._fit_sources)
        self.tabs.currentChanged.connect(self._find)
        self.form.rows.addWidget(self.tabs)

    def _find(self):
        if self.results is not None or self.tabs.currentIndex() != 0 or self.host.current_page is not self:
            return
        self.results = CandidateResults()
        self.results.found.connect(self._add_candidate, Qt.QueuedConnection)
        self.results.finished.connect(self._discovered, Qt.QueuedConnection)
        self.discovering = True
        self._updated(self.row)
        job = FindCandidates(self.row.model, self.icons, self.results, self.cancelled,
                             self.icons.location(self.automatic))
        QThreadPool.globalInstance().start(job)

    def _source_label(self, kind):
        if kind in ('snapd', 'appstream'):
            return 'snapd' if kind == 'snapd' else 'AppStream'
        key = {'file': 'icons.file', 'drop': 'icons.image', 'theme': 'icons.system',
               'desktop': 'launch.desktop', 'local': 'icons.local', 'repository': 'repository',
               'catalogue': 'icons.catalogue'}.get(kind, 'icons.personal')
        return self.i18n[key].capitalize() if kind == 'repository' else self.i18n[key]

    def _add_candidate(self, kind, location, image):
        if self.cancelled.is_set() or self.saving or location == self.icons.location(self.automatic):
            return
        icon = QIcon.fromTheme(location) if image is None else QIcon(QPixmap.fromImage(image))
        if icon.isNull() or icon.pixmap(32, 32).isNull():
            return
        label = f'{self._source_label(kind)} · {location}'
        item = QListWidgetItem(icon, label)
        item.setToolTip(escape(label))
        item.setData(Qt.UserRole, (kind, location))
        self.found.addItem(item)
        self.found.show()
        self._fit_sources()

    def _discovered(self):
        if not self.cancelled.is_set():
            self.discovering = False
            self._updated(self.row)

    def _select_found(self):
        items = self.found.selectedItems()
        if items:
            item = items[0]
            kind, location = item.data(Qt.UserRole)
            self._choose(item.icon(), kind, location, item.text())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_sources()

    def _fit_sources(self):
        # Reserve the current icon, preview and footer. Only the results scroll inside the grid.
        # QTabWidget includes inactive pages in its minimum height.
        system = self.tabs.currentWidget() is self.theme
        self.theme.categories.setVisible(system)
        height = self.tabs.minimumSizeHint().height()
        if system or (self.tabs.currentIndex() == 0 and self.found.count()):
            extra = self.theme.categories.sizeHint().height() + self.theme.layout().spacing() if system else 0
            height = max(height, self.height() - 390 + extra)
        self.tabs.setFixedHeight(height)

    def _preview(self):
        widget = _card()
        card = widget.layout()
        info = QVBoxLayout()
        info.setAlignment(Qt.AlignVCenter)
        info.addWidget(FormLabel(self.i18n['launcher.preview'], 'group'))
        self.status = FormLabel('')
        info.addWidget(self.status)
        card.addLayout(info, 1)
        self.small = _image(self.host.table_apps.DEFAULT_ICON_SIZE.width(), '16×16')
        self.large = _image(ICON_AREA, '80×80')
        for label in (self.small, self.large):
            column = QVBoxLayout()
            column.addWidget(label, 1, Qt.AlignCenter)
            column.addWidget(QLabel(label.accessibleName()), 0, Qt.AlignCenter)
            card.addLayout(column)
        self.form.rows.addWidget(widget)
        self.error = FormLabel('')
        self.error.hide()
        self.form.rows.addWidget(self.error)

    def _buttons(self, layout):
        buttons = QHBoxLayout()
        self.reset = DialogButton(self.i18n['icons.reset'])
        self.reset.clicked.connect(self._reset)
        buttons.addWidget(self.reset)
        buttons.addStretch()
        self.cancel = DialogButton(self.i18n['cancel'].capitalize())
        self.cancel.setObjectName('cancel')
        self.cancel.clicked.connect(self.back)
        self.save = DialogButton(self.i18n['prefs.save'])
        self.save.setObjectName('ok')
        self.save.setEnabled(False)
        self.save.clicked.connect(self._save)
        add_dialog_buttons(buttons, cancel=self.cancel, confirm=self.save)
        layout.addLayout(buttons)

    def _pixmap(self, icon, label):
        label.setPixmap(icon.pixmap(self.host.windowHandle(), label.size()))

    def _show(self, icon, status):
        self._pixmap(icon, self.small)
        self._pixmap(icon, self.large)
        self.status.setText(status)

    def _updated(self, row):
        if self.saving or (row is not self.row and row is not self.automatic):
            return
        choice = self.icons.choice(self.row)
        if choice and self.automatic is self.row:
            self.automatic = self.icons.automatic_preview(self.row)
        current = self.icons.icon(self.row)
        self._pixmap(current, self.current)
        location = self.icons.location(self.row)
        source = self.i18n['icons.default' if current is self.icons.placeholder else 'icons.auto']
        if choice:
            source = self._source_label(choice.source)
            if choice.source == 'drop':
                location = self.icons.choices.directory / choice.filename
        self.source.setText(f"{self.i18n['source'].capitalize()} · {source}")
        self.path.setText(f"{self.i18n['inspector.path']} · {location or '—'}")
        self.reset.setEnabled(choice is not None)
        auto = self.icons.icon(self.automatic)
        available = auto is not self.icons.placeholder
        self.candidate.setEnabled(available)
        self.candidate.setIcon(auto if available else QIcon())
        self.origin.setText((self.icons.location(self.automatic) or self.i18n['icons.auto']) if available
                            else self.i18n['screenshots.image.loading' if self.discovering else 'icons.empty'])
        self.candidate.setVisible(available or not self.found.count())
        self.origin.setVisible(available or not self.found.count())
        if self.resetting:
            self._show(auto, self.i18n['icons.auto'])
        elif not self.generation:
            self._show(current, source)

    def _clear(self, source=None):
        if source != 'theme':
            self.theme.clear_selection()
        if source in (None, 'theme', 'automatic'):
            self.found.clearSelection()
        self.generation += 1
        self.selection = None
        self.resetting = False
        self.save.setEnabled(False)
        self.error.hide()

    def _pin(self):
        icon = self.icons.icon(self.automatic)
        if icon is self.icons.placeholder:
            return
        self._choose(icon, 'automatic', self.icons.location(self.automatic) or 'automatic', self.i18n['icons.personal'])

    def _choose_theme(self, icon, name):
        if icon is None:
            self._clear('theme')
            self._show(self.icons.icon(self.row), self.i18n['screenshots.image.loading'])
            return
        self._choose(icon, 'theme', name, name)

    def _choose(self, icon, source, location, label):
        self._clear(source)
        image = icon.pixmap(PREVIEW_SIDE, PREVIEW_SIDE).toImage()
        if image.isNull():
            self._show(self.icons.icon(self.row), self.i18n['icons.invalid'])
            return
        self.selection = image, source, location
        self._show(QIcon(QPixmap.fromImage(image)), label)
        self.save.setEnabled(True)

    def _reset(self):
        self._clear()
        self.resetting = True
        self.tabs.setCurrentIndex(0)
        self._show(self.icons.icon(self.automatic), self.i18n['icons.auto'])
        self.save.setEnabled(True)

    def _browse(self):
        path, _ = QFileDialog.getOpenFileName(self, self.i18n['icons.browse'], '',
                                              'PNG, SVG (*.png *.svg *.PNG *.SVG)',
                                              options=QFileDialog.DontResolveSymlinks)
        if path:
            self._drop(Path(path))

    def _drop(self, payload):
        self._clear()
        self.tabs.setCurrentWidget(self.target)
        self._show(self.icons.icon(self.row), self.i18n['screenshots.image.loading'])
        self.location = str(payload) if isinstance(payload, Path) else None
        QThreadPool.globalInstance().start(ReadDrop(payload, self.generation, self.result))

    def _loaded(self, generation, image):
        if generation != self.generation or self.host.current_page is not self:
            return
        if image is None:
            self._show(self.icons.icon(self.row), self.i18n['icons.invalid'])
            return
        self.selection = image, 'file' if self.location else 'drop', self.location or 'image'
        self._show(QIcon(QPixmap.fromImage(image)), self.location or self.i18n['icons.image'])
        self.save.setEnabled(True)

    def _save(self):
        if self.saving or not (self.resetting or self.selection):
            return
        self.saving = True
        self.setEnabled(False)
        try:
            if self.host.table_apps.model().row_for(self.row) < 0 or icon_key(self.row.model) != self.key:
                raise ValueError('Stale installation')
            if self.resetting:
                self.icons.reset_choice(self.row)
            else:
                self.icons.save_choice(self.row, *self.selection)
        except ValueError as error:
            self._finished(self.key, error)

    def _finished(self, key, error):
        if not self.saving or key != self.key:
            return
        self.saving = False
        if error is None:
            self.back()
        else:
            self.setEnabled(True)
            self.error.setText(self.i18n['icons.failed'])
            self.error.show()
            self.form.ensureWidgetVisible(self.error)

    def can_leave(self, after_save=None):
        if self.saving:
            return False
        self.theme.cancelled.set()
        self.cancelled.set()
        if self.automatic is not self.row:
            self.icons.release_preview(self.automatic)
        return True
