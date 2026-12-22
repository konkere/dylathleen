"""Details and actions for the visible selection, and shortcuts to the installed inventory."""
import json
import os
from datetime import datetime

from PyQt5.QtCore import QEvent, QPointF, QRectF, QSize, QSettings, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QColor, QFontMetrics, QIcon, QPainter, QPen, QPixmap, QTextLayout, QTextOption
from PyQt5.QtWidgets import QGridLayout, QHBoxLayout, QLabel, QPushButton, QScrollArea, QSizePolicy, \
    QToolButton, QVBoxLayout, QWidget

from dylathleen.api.abstract.controller import InventoryState
from dylathleen.api.progress import package_key
from dylathleen.commons.html import description_text
from dylathleen.commons.icon_choices import icon_key
from dylathleen.gems.appimage.model import AppImage
from dylathleen.gems.bin.model import BinApplication
from dylathleen.gems.debget.model import DebGetApplication
from dylathleen.gems.flatpak.model import FlatpakApplication
from dylathleen.gems.snap.model import SnapApplication
from dylathleen.view.core.profile import get_profile
from dylathleen.view.qt.icon_drop import IconDropTarget
from dylathleen.view.qt.package_actions import inspector_actions, upgrade_build
from dylathleen.view.qt.package_list import ALL_PACKAGE_TYPES, summarize_packages
from dylathleen.view.qt.package_type_list import BACKEND_GLYPHS, package_type_icon
from dylathleen.view.qt.runtime_usage import (DEPENDENCY_GLYPHS, RuntimeUsage, dependency_count_label,
                                             dependency_directions, dependency_links, dependency_object_name)
from dylathleen.view.qt.workspace_icons import glyph_pixmap
from dylathleen.view.qt.view_model import PackageViewStatus
from dylathleen.view.util import resource


BACKENDS = {FlatpakApplication: 'flatpak', SnapApplication: 'snap', AppImage: 'AppImage',
            DebGetApplication: 'debget', BinApplication: 'bin'}
NAMES = {'flatpak': 'Flatpak', 'snap': 'Snap', 'AppImage': 'AppImage', 'debget': 'deb-get', 'bin': 'bin'}
ICON_AREA = 80


class InventorySummary:
    KEY = 'inventory/summary_v1'
    ATTEMPT = 'inventory/attempt_v1'

    def __init__(self):
        self.settings = QSettings(str(get_profile().config_dir / 'windows.ini'), QSettings.IniFormat)
        self.enabled = tuple(sorted(NAMES, key=lambda name: NAMES[name].casefold()))
        self.checking = False
        self.saved = {}
        self.states = {}
        self.upgraded = {}
        self.last_check = None
        self.last_attempt = None
        self.attempt_states = {}
        try:
            attempt = json.loads(self.settings.value(self.ATTEMPT, ''))
            states = attempt['states']
            if isinstance(states, dict) and states.keys() <= NAMES.keys():
                parsed = {name: InventoryState(value) for name, value in states.items()}
                self.last_attempt = datetime.fromisoformat(attempt['time'])
                self.attempt_states = parsed
        except (ValueError, KeyError, TypeError, RecursionError):
            pass
        self.counts = {}
        self.installed_models = {}
        try:
            data = json.loads(self.settings.value(self.KEY, ''))
            counts = data['counts']
            if not isinstance(counts, dict) or not counts or not counts.keys() <= NAMES.keys():
                return
            for values in counts.values():
                if (not isinstance(values, dict) or values.keys() != {'apps_count', 'updates'}
                        or any(type(n) is not int or not 0 <= n <= 2**31 - 1 for n in values.values())):
                    return
            self.last_check = datetime.fromisoformat(data['checked'])
            self.saved = counts
        except (ValueError, KeyError, TypeError, RecursionError):
            pass

    def configure(self, manager):
        selected = {BACKENDS[cls] for cls in manager.get_enabled_types() if cls in BACKENDS}
        if selected == set(self.enabled):
            return
        self.enabled = tuple(sorted(selected, key=lambda name: NAMES[name].casefold()))
        removed = self.saved.keys() - selected
        for mapping in (self.states, self.counts, self.saved):
            for name in mapping.keys() - selected:
                del mapping[name]
        self.installed_models = {key: model for key, model in self.installed_models.items()
                                 if model.get_type() in selected}
        if removed:
            self._store()

    def using_saved(self, name):
        return name in self.saved and self.states.get(name) in (
            None, InventoryState.FAILED, InventoryState.UNAVAILABLE)

    def save_checked(self, result):
        # A targeted reread (e.g. after a transaction) is not a full check attempt.
        if result.get('requested'):
            return
        self.last_attempt = datetime.now()
        self.attempt_states = self.states.copy()
        for pkg in result['installed'] or ():
            if pkg.update_issue and pkg.update_issue.failed:
                self.attempt_states[pkg.get_type()] = InventoryState.FAILED
        self.settings.setValue(self.ATTEMPT, json.dumps({
            'time': self.last_attempt.isoformat(),
            'states': {name: state.value for name, state in self.attempt_states.items()}}))
        active = set(self.attempt_states.values()) - {InventoryState.UNAVAILABLE}
        if result['installed'] is None or active != {InventoryState.CHECKED}:
            self.settings.sync()
            return
        self.last_check = self.last_attempt
        self.saved = {name: {key: self.counts[name][key] for key in ('apps_count', 'updates')}
                      for name, state in self.states.items() if state == InventoryState.CHECKED}
        self._store()

    def _store(self):
        if self.saved:
            self.settings.setValue(self.KEY, json.dumps({'checked': self.last_check.isoformat(), 'counts': self.saved}))
        else:
            self.last_check = None
            self.settings.remove(self.KEY)
        self.settings.sync()

    def record(self, result):
        self.checking = False
        requested = result.get('requested')
        states = result.get('states', {})
        # Local confirmation is valid only for this reread of the affected backends.
        self.upgraded = {key: build for key, build in self.upgraded.items() if requested and key[0] not in requested}
        if result.get('upgraded'):
            for model in result['installed'] or ():
                key = package_key(model)
                target = result['upgraded'].get(key)
                if target and target == upgrade_build(model, target=False):
                    self.upgraded[key] = (model, target)
        if not requested:
            self.states.clear()
        for cls in requested or BACKENDS:
            if BACKENDS.get(cls) in self.enabled:
                state = states.get(cls)
                if state is None:
                    if result['installed'] is None:
                        state = InventoryState.FAILED
                    elif states:
                        state = InventoryState.UNAVAILABLE
                    else:
                        state = InventoryState.UNCHECKED
                self.states[BACKENDS[cls]] = state

    def recount(self, packages):
        self.installed_models = {}
        groups = {name: [] for name in self.enabled}
        for row in packages:
            name = row.model.get_type()
            if name in groups:
                groups[name].append(row)
                self.installed_models[row.key] = row.model
        self.counts = {name: summarize_packages(rows) for name, rows in groups.items()}

    def count(self, backend, key):
        names = self.enabled if backend == ALL_PACKAGE_TYPES else (backend,)
        # The installed shortcut selects applications. Updates also cover runtimes.
        metric = 'apps_count' if key == 'installed' else 'updates'
        total = 0
        if not self.states and self.saved:
            if backend == ALL_PACKAGE_TYPES:
                return str(sum(values[metric] for values in self.saved.values()))
            return str(self.saved[backend][metric]) if backend in self.saved else '—'
        complete = True
        saved = False
        for name in names:
            if self.using_saved(name):
                total += self.saved[name][metric]
                saved = True
                complete = False
                continue
            value = self.counts.get(name, {}).get(metric, 0)
            state = self.states.get(name)
            if backend == ALL_PACKAGE_TYPES and state == InventoryState.UNAVAILABLE and not value:
                continue
            total += value
            known = state == InventoryState.CHECKED or (key == 'installed' and state == InventoryState.UNCHECKED)
            complete &= known
        if complete and (total or any(self.states.get(n) not in (None, InventoryState.UNAVAILABLE) for n in names)):
            return str(total)
        return f'{total} ?' if total or saved else '—'


def _wrapped_lines(value, font, width, anywhere=False):
    text = QTextLayout(value.replace('\n', '\u2028'), font)
    options = QTextOption()
    options.setWrapMode(QTextOption.WrapAnywhere if anywhere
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
        return _wrapped_lines(self.text(), self.font(), width, self.objectName() == 'inspector_version')

    def heightForWidth(self, width):
        return self._lines(width)[1]

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setPen(self.palette().windowText().color())
        self._lines(self.width())[0].draw(painter, QPointF())


class FitWrappedLabel(WrappedLabel):
    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.setMinimumHeight(self.heightForWidth(self.width()))


class ActionButton(QPushButton):
    """A grid cell with a glyph and a label. The label yields before the panel would scroll sideways."""

    def __init__(self, name, label, icon=None, tooltip=None):
        super().__init__(label)
        self.setObjectName(name)
        self.setProperty('action', 'true')
        self.setCursor(Qt.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setAccessibleName(label)
        self.setToolTip(tooltip)
        if icon is not None:
            self.setIcon(icon)

    def wrap_label(self, width):
        """Use native multiline button painting and keep the original accessible name."""
        label = self.text()
        chrome = self.sizeHint().width() - self.fontMetrics().horizontalAdvance(label)
        lines, _ = _wrapped_lines(label, self.font(), width - chrome)
        # QTextLine offsets count UTF-16 code units, including surrogate pairs.
        encoded = label.encode('utf-16-le')
        parts = []
        for index in range(lines.lineCount()):
            line = lines.lineAt(index)
            start = 2 * line.textStart()
            parts.append(encoded[start:start + 2 * line.textLength()].decode('utf-16-le').rstrip())
        self.setText('\n'.join(parts))
        self.setToolTip(label)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Enter, Qt.Key_Return):
            self.click()
            event.accept()
            return
        super().keyPressEvent(event)


class LaunchIcon(QToolButton):
    """The application icon of the card. A Lucide play badge marks it as the launch control."""
    BADGE = 26

    def __init__(self, pixmap, colors, glyph):
        super().__init__()
        self.setFixedSize(ICON_AREA, ICON_AREA)
        self.setCursor(Qt.PointingHandCursor)
        self.pixmap = pixmap
        self.colors = colors
        self.glyph = glyph

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Enter, Qt.Key_Return):
            self.click()
            event.accept()
            return
        super().keyPressEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        colors, enabled = self.colors, self.isEnabled()
        if self.hasFocus() or (enabled and self.underMouse()):
            painter.setPen(QPen(QColor(colors['accent' if self.hasFocus() else 'line']), 1))
            painter.setBrush(QColor(colors['hover']) if enabled else Qt.NoBrush)
            painter.drawRoundedRect(QRectF(0.5, 0.5, self.width() - 1, self.height() - 1), 8, 8)
        self.style().drawItemPixmap(painter, self.rect(), Qt.AlignCenter, self.pixmap)
        side = self.BADGE
        # A gap in the panel color keeps the badge readable over any icon.
        x, y = self.width() - side - 1, self.height() - side - 1
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(colors['surface']))
        painter.drawEllipse(QRectF(x, y, side, side))
        painter.setBrush(QColor(colors['primary'] if enabled else colors['soft']))
        painter.drawEllipse(QRectF(x + 2, y + 2, side - 4, side - 4))
        size = 12
        play = self.glyph('play', colors['primary_text'] if enabled else colors['disabled'], size)
        offset = (side - 4 - size) / 2
        painter.drawPixmap(QPointF(x + 2 + offset, y + 2 + offset), play)


def backend_icon(model, path, fallback, colors):
    """A backend operation keeps its own icon. The type icon resolves to the glyph of the navigator."""
    if path == model.get_type_icon_path():
        return package_type_icon(model.get_type(), path, colors)
    icon = QIcon(path) if os.path.isabs(path) else QIcon.fromTheme(path)
    return fallback if icon.isNull() else icon


class PackageInspector(QScrollArea):
    WIDTH = 320
    MARGINS = (15, 14, 15, 14)
    INFORMATIVE, WORKING = 'informative', 'working'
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
        self.state = self.INFORMATIVE
        self._active_key = None
        self._focusable = []
        self._switch = None
        self._batch = False
        self._resume_focus = None
        self._runtime_usage = False
        self._runtime_return_offset = 0
        self.hide()

    def render(self, force=False):
        row = self.table.active_package()
        if self.isHidden():
            if row is None or row.key != self._active_key:
                self.state = self.INFORMATIVE
            return
        batch, marks = self.table.batch()
        if batch:
            row = None
        if not force and self.widget() and row is self.active and not batch and not self._batch:
            return
        # Another package, or none, brings back the informative view. The same package keeps its state
        # through a refreshed list or a changed installation identity.
        changed = row is None or (row is not self.active and row.key != self._active_key)
        scroll = self.verticalScrollBar().value() if row is self.active else 0
        focus = self._focused_name()
        if changed:
            self.state = self.INFORMATIVE
            self._runtime_usage = False
        self._batch = bool(batch)
        self.active = row
        self._active_key = row.key if row is not None else None
        old = self.takeWidget()
        details = old.findChild(QScrollArea, 'inspector_details') if old and row is not None else None
        offset = details.verticalScrollBar().value() if details and not changed else 0
        if old:
            old.hide()
            old.deleteLater()
        body = QWidget(self.viewport())
        body.setObjectName('inspector_body')
        layout = QVBoxLayout(body)
        layout.setContentsMargins(*self.MARGINS)
        layout.setSpacing(7)
        self._focusable = []
        self._switch = None
        if batch:
            layout.addWidget(WrappedLabel(self.i18n['batch.selected'].format(len(batch)), 'title'))
            actions = list(self.table.batch_actions(batch, marks))
            if not any(name == 'upgrade' for name, *_ in actions):
                layout.addWidget(WrappedLabel(self.i18n['batch.unavailable'], 'caption'))
            for name, label, glyph, callback in actions:
                button = self._track(ActionButton('batch_' + name, label,
                                                  self.glyph_icon(glyph, 'red' if name == 'uninstall' else 'muted')))
                button.clicked.connect(callback)
                layout.addWidget(button)
        elif row is None:
            self._overview(layout)
        elif self._runtime_usage in dependency_directions(row.model):
            layout.addWidget(RuntimeUsage(row.model, self.i18n, direction=self._runtime_usage,
                                          back=self._close_runtime_usage))
        else:
            self._runtime_usage = False
            self._card(layout, row)
        if row is None:
            layout.addStretch(1)
        self.setWidget(body)
        body.show()
        self.verticalScrollBar().setValue(scroll)
        if offset and not self._runtime_usage:
            body.findChild(QScrollArea, 'inspector_details').verticalScrollBar().setValue(offset)
        self._link_focus()
        if focus is not None:
            self._refocus(focus, None if changed else self._switch)

    def show_runtime_usage(self, direction='used_by'):
        row = self.table.active_package()
        if (self._runtime_usage == direction or row is None or self._batch
                or direction not in dependency_directions(row.model)):
            return
        if not self._runtime_usage:
            details = self.widget().findChild(QScrollArea, 'inspector_details')
            self._runtime_return_offset = details.verticalScrollBar().value() if details else 0
        self._runtime_usage = direction
        self.render(force=True)
        self.widget().findChild(QPushButton, 'runtime_usage_back').setFocus()

    def _close_runtime_usage(self):
        direction = self._runtime_usage
        self._runtime_usage = False
        self.render(force=True)
        details = self.widget().findChild(QScrollArea, 'inspector_details')
        if details:
            details.verticalScrollBar().setValue(self._runtime_return_offset)
            button = details.findChild(QPushButton, dependency_object_name(direction, inspector=True))
            if button:
                button.setFocus()

    def show_state(self, state):
        if state == self.state:
            return
        self.state = state
        self.render(force=True)
        self.verticalScrollBar().setValue(0)
        if self.active is not None:
            self.widget().findChild(QScrollArea, 'inspector_details').verticalScrollBar().setValue(0)

    def _glyph(self, name, color, size):
        return glyph_pixmap(name, color, size, self.devicePixelRatioF())

    def glyph_icon(self, name, role='muted'):
        icon = QIcon()
        for mode, color in ((QIcon.Normal, role), (QIcon.Disabled, 'disabled')):
            icon.addPixmap(self._glyph(name, self.colors[color], 16), mode)
        return icon

    def _track(self, widget):
        """Follow the control that holds the keyboard focus, to bring it back after a redraw."""
        widget.setFocusPolicy(Qt.StrongFocus)
        widget.installEventFilter(self)
        self._focusable.append(widget)
        return widget

    def eventFilter(self, watched, event):
        if event.type() == QEvent.FocusOut and not self.isEnabled():
            self._resume_focus = watched.objectName()
        elif event.type() == QEvent.FocusIn:
            self._resume_focus = None
        return super().eventFilter(watched, event)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.EnabledChange and self.isEnabled() and self._resume_focus is not None:
            QTimer.singleShot(0, self._resume)

    def _resume(self):
        name, self._resume_focus = self._resume_focus, None
        if name is not None and self.isEnabled() and self.window().focusWidget() is None:
            self._refocus(name, self._switch if self.active else None)

    def _focused_name(self):
        body = self.widget()
        focused = self.window().focusWidget() if body is not None else None
        if focused in self._focusable:
            return focused.objectName()
        return None

    def _refocus(self, name, fallback):
        """Keep the keyboard on the same control of a redrawn card, or on its state button."""
        body = self.widget()
        if body is None:
            return
        widget = next((control for control in self._focusable if control.objectName() == name), None)
        if widget is None or not (widget.isEnabled() and widget.focusPolicy() & Qt.TabFocus):
            widget = fallback
        if widget is not None:
            widget.setFocus(Qt.OtherFocusReason)

    def _link_focus(self):
        """Tab passes from the table to the card controls, then on to the rest of the window."""
        anchor = self
        for widget in self._focusable:
            QWidget.setTabOrder(anchor, widget)
            anchor = widget

    def _header(self, layout, pixmap, title, subtitle, launch=None):
        header = QHBoxLayout()
        header.setSpacing(12)
        if launch is None:
            image = QLabel()
            image.setFixedSize(ICON_AREA, ICON_AREA)
            image.setAlignment(Qt.AlignCenter)
            image.setPixmap(pixmap)
        else:
            image = self._launch_control(pixmap, launch)
        header.addWidget(image, 0, Qt.AlignTop)
        text = QVBoxLayout()
        text.setSpacing(4)
        text.addStretch()
        text.addWidget(FitWrappedLabel(title, 'title'))
        text.addWidget(WrappedLabel(subtitle, 'caption'))
        header.addLayout(text, 1)
        layout.addLayout(header)
        layout.addSpacing(5)
        return text

    def _pixmap(self, icon):
        pixmap = icon.pixmap(self.window().windowHandle(), QSize(ICON_AREA, ICON_AREA))
        if pixmap.isNull():
            pixmap = self.table.placeholder_icon.pixmap(QSize(ICON_AREA, ICON_AREA))
        return pixmap

    def _launch_control(self, pixmap, row):
        """The card icon launches through the same path and target checks as the Play control of the table."""
        model = row.model
        available = model.can_be_run()
        button = self._track(LaunchIcon(pixmap, self.colors, self._glyph))
        button.setObjectName('inspector_launch')
        button.setAccessibleName(f"{self.i18n['table.packages.launch']} — {row.name}")
        button.setToolTip(self.i18n['action.run.tooltip'] if available
                          else self.i18n[model.get_launch_disabled_reason() or 'icon_button.tooltip.disabled'])
        button.setEnabled(available)
        button.clicked.connect(lambda: self.table.window.begin_launch_package(row))
        if icon_key(model):
            # Keep accepting images when launching this application is unavailable.
            target = IconDropTarget()
            target.setFixedSize(button.size())
            button.setParent(target)
            target.dropped.connect(lambda payload: self._drop_icon(row, payload))
            return target
        return button

    def _drop_icon(self, row, payload):
        if self.isEnabled() and self.table.active_package() is row:
            self.table.window.show_icon_picker(row, payload)

    def fit_overview(self, small, compact):
        # Reserve the same width for the overview and cards to keep the table stable on selection.
        font = self.font()
        font.setPixelSize(small)
        captions = QFontMetrics(font)
        columns = sum(max(70, captions.size(0, self.i18n[key].capitalize()).width())
                      for key in ('installed', 'updates'))
        font.setPixelSize(compact)
        titles = QFontMetrics(font)
        backend = max(titles.size(0, name).width() for name in NAMES.values())
        # Icon, icon spacing and two column gaps, including room for a vertical scrollbar.
        overhead = self.MARGINS[0] + self.MARGINS[2] + 16 + 4 + 2 * 5 + self.verticalScrollBar().sizeHint().width()
        self.setFixedWidth(max(self.WIDTH, columns + backend + overhead))

    def _overview(self, layout):
        profile = get_profile()
        header = self._header(layout, self._pixmap(QIcon(resource.get_path('img/logo.svg'))),
                              profile.title.removesuffix(' Preview'),
                              profile.version.replace('+preview', ' · Preview '))
        header.addStretch()
        if self.summary.checking or (self.summary.saved and not self.summary.states):
            caption = []
            if self.summary.saved and not self.summary.states:
                caption.append(self.i18n['inspector.saved'])
            if self.summary.checking:
                caption.append(self.i18n['inspector.checking'])
            layout.addWidget(WrappedLabel(' · '.join(caption), 'caption'))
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
        for index, name in enumerate((ALL_PACKAGE_TYPES, *self.summary.enabled), 1):
            title = NAMES.get(name, self.i18n['inspector.total'])
            meta = QVBoxLayout()
            meta.setSpacing(1)
            line = QHBoxLayout()
            if name in BACKEND_GLYPHS:
                glyph = QLabel()
                glyph.setPixmap(self._glyph(BACKEND_GLYPHS[name], self.colors['backends'][name], 16))
                line.addWidget(glyph)
            line.setSpacing(4)
            backend = QLabel(title)
            backend.setProperty('detail', 'backend')
            line.addWidget(backend, 1)
            meta.addLayout(line)
            state = self.summary.states.get(name)
            if index > 1:
                status = self.i18n['inspector.' + (state.value if state else 'unknown')]
                if self.summary.using_saved(name):
                    status = (status + ' · ' if state else '') + self.i18n['inspector.saved']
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
                button.setEnabled(value != '—' and bool(self.summary.states) and not self.summary.using_saved(name))
                button.setCursor(Qt.PointingHandCursor)
                button.clicked.connect(lambda _, backend=name, updates=col == 2: self.shortcut.emit(backend, updates))
                grid.addWidget(self._track(button), index, col)
        layout.addLayout(grid)
        stamp = self.summary.last_check
        self._field(layout, self.i18n['inspector.last_check'],
                    stamp.strftime('%d.%m.%Y %H:%M') if stamp else self.i18n['inspector.unknown'],
                    self.i18n['inspector.check_scope'])
        attempt = self.summary.last_attempt
        if attempt:
            states = self.summary.attempt_states
            missing = [f"{NAMES[name]} · {self.i18n['inspector.' + states[name].value]}"
                       for name in sorted(states, key=lambda key: NAMES[key].casefold())
                       if states[name] != InventoryState.CHECKED]
            outcome = ', '.join(missing) or self.i18n['inspector.checked' if states else 'inspector.unknown']
            self._field(layout, self.i18n['inspector.last_attempt'],
                        f"{attempt:%d.%m.%Y %H:%M} · {outcome}")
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

    def _toggle(self):
        self.show_state(self.INFORMATIVE if self.state == self.WORKING else self.WORKING)

    def _action_button(self, row, item):
        removal = item.id == 'uninstall'
        icon = self.glyph_icon(item.glyph, 'red' if removal else 'muted')
        if item.icon_path:
            icon = backend_icon(row.model, item.icon_path, icon, self.colors)
        label = item.label
        if item.id in ('install', 'uninstall'):
            label = self.i18n['manage_window.apps_table.row.actions.' + item.id]
        button = self._track(ActionButton('inspector_' + item.id, '' if removal else label, icon, item.tooltip))
        button.setAccessibleName(f'{label} — {row.name}')
        button.clicked.connect(lambda checked=False: item.run(self.table.window, row))
        return button

    def _action_width(self):
        # Reserve one scrollbar irrespective of the previous card's scroll position.
        return self.contentsRect().width() - self.MARGINS[0] - self.MARGINS[2] - self.verticalScrollBar().sizeHint().width()

    def _operations(self, layout, row, actions):
        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(8)
        layout.addLayout(grid)
        room = self._action_width()
        half = (room - grid.horizontalSpacing()) // 2
        line, column = 0, 0
        for item in actions:
            button = self._action_button(row, item)
            button.setParent(layout.parentWidget())
            button.ensurePolished()
            natural_width = button.sizeHint().width()
            span = 2 if len(actions) == 1 or natural_width > half else 1
            if natural_width > room:
                button.wrap_label(room)
            if column and span == 2:
                line, column = line + 1, 0
            grid.addWidget(button, line, column, 1, span)
            column += span
            if column == 2:
                line, column = line + 1, 0
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)

    def _action_bar(self, layout, row, extra, removal):
        bar = QHBoxLayout()
        bar.setSpacing(8)
        layout.addLayout(bar)
        if extra:
            working = self.state == self.WORKING
            label = self.i18n['inspector.back' if working else 'inspector.actions']
            self._switch = self._track(ActionButton('inspector_back' if working else 'inspector_actions',
                                                    label, self.glyph_icon('arrow-left' if working else 'list')))
            self._switch.setAccessibleName(f'{label} — {row.name}')
            self._switch.clicked.connect(self._toggle)
            bar.addWidget(self._switch, 1)
            self._switch.ensurePolished()
        else:
            # Keep removal away from the launch icon even without a state switch.
            bar.addStretch(1)
        if removal:
            trash = self._action_button(row, removal)
            bar.addWidget(trash)
            trash.ensurePolished()
            side = trash.sizeHint().height()
            if self._switch:
                room = self._action_width() - bar.spacing() - max(side, self._switch.sizeHint().height())
                if self._switch.sizeHint().width() > room:
                    self._switch.wrap_label(room)
                side = self._switch.sizeHint().height()
            trash.setFixedSize(side, side)

    def _card(self, layout, row):
        model = row.model
        tr = self.i18n
        backend = model.get_type()
        # Launching is inapplicable to what is not an installed application. An installed application
        # that cannot be run at the moment shows the blocked control and the reason.
        launch = row if model.installed and model.is_application() else None
        header = self._header(layout, self._pixmap(self.table.application_icon(row)),
                              model.get_display_name() or model.name,
                              tr['installed' if model.installed else 'not_installed'].capitalize(), launch)
        line = QHBoxLayout()
        glyph = QLabel()
        line.setSpacing(5)
        icon = package_type_icon(backend, model.get_type_icon_path(), self.colors)
        glyph.setPixmap(icon.pixmap(self.window().windowHandle(), QSize(16, 16)))
        line.addWidget(glyph)
        label = NAMES.get(backend, row.get_type_label())
        if model.installed:
            scope = getattr(model, 'installation', None) or getattr(model, 'scope', None)
            scope = scope or ('user' if backend == 'AppImage' else 'system')
            label += ' · ' + tr['launcher.' + scope]
        line.addWidget(WrappedLabel(label, 'caption'), 1)
        header.addLayout(line)
        header.addStretch()
        actions = inspector_actions(row, tr)
        removal = next((op for op in actions if op.id == 'uninstall'), None)
        primary = [op for op in actions if op.id in ('upgrade', 'install')]
        if not model.installed and actions and actions[0].id not in ('info', 'screenshots'):
            primary = actions[:1]  # Backend-specific alternative installation.
        if primary:
            self._operations(layout, row, primary)
        extra = [op for op in actions if op is not removal and op not in primary]
        if extra or removal:
            self._action_bar(layout, row, extra, removal)

        # Only the information and expanded operations scroll on a short card.
        area = QScrollArea()
        area.setObjectName('inspector_details')
        area.setWidgetResizable(True)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        area.setFocusPolicy(Qt.NoFocus)
        area.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        area.setMinimumHeight(64)
        body = QWidget()
        details = QVBoxLayout(body)
        details.setContentsMargins(0, 0, 0, 0)
        details.setSpacing(7)
        if extra and self.state == self.WORKING:
            self._operations(details, row, extra)
        window_status = self.table.icons.window_status(row)
        if window_status:
            status_label = WrappedLabel(tr['icons.window.' + window_status], 'caption')
            status_label.setToolTip(self.table.icons.window_tooltip(row))
            details.addWidget(status_label)
        self._details(details, row)
        details.addStretch(1)
        area.setWidget(body)
        layout.addWidget(area, 1)

    def _details(self, layout, row):
        model = row.model
        tr = self.i18n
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
        if model.installed and isinstance(model, (FlatpakApplication, SnapApplication)):
            self._dependency_controls(layout, model)
        if isinstance(model, FlatpakApplication):
            self._field(layout, 'Ref', model.ref or model.branch)
            self._field(layout, 'Runtime', model.required_runtime)
            if model.runtime:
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

    def _dependency_controls(self, layout, model):
        directions = dependency_directions(model)
        if not directions:
            if model.dependencies is None and dependency_links(model, 'used_by') is None:
                key = 'flatpak.runtime.unknown' if getattr(model, 'runtime', False) else 'dependency.unknown'
                layout.addWidget(WrappedLabel(self.i18n[key], 'caption'))
            return
        buttons = QHBoxLayout()
        layout.addLayout(buttons)
        for direction in directions:
            label = dependency_count_label(self.i18n, model, direction)
            count = str(len(dependency_links(model, direction)))
            button = self._track(ActionButton(dependency_object_name(direction, inspector=True), count,
                                              self.glyph_icon(DEPENDENCY_GLYPHS[direction]), label))
            button.setAccessibleName(label)
            button.clicked.connect(lambda _, selected=direction: self.show_runtime_usage(selected))
            buttons.addWidget(button, 1)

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
        _, problem = model.update_check_text(tr)
        uncertain = (problem or ignored or getattr(model, 'update_error', None) or getattr(model, 'pinned', False)
                     or getattr(model, 'update_unverified', False) or row.status == PackageViewStatus.LOADING
                     or state in (InventoryState.FAILED, InventoryState.INCOMPLETE, InventoryState.UNAVAILABLE))
        confirmed = False
        if model.update and not uncertain:
            role, icon = 'outdated', 'circle-arrow-up'
        else:
            role, icon = 'uncertain', 'circle-help'
            if not uncertain and version and self.summary.installed_models.get(row.key) is model:
                previous, build = self.summary.upgraded.get(package_key(model), (None, None))
                confirmed = (state == InventoryState.UNCHECKED and previous is model
                             and build == upgrade_build(model, target=False))
                if state == InventoryState.CHECKED or confirmed:
                    role, icon = 'current', 'circle-check'
        self._version(layout, tr['version'].capitalize(), version or '—', role, icon,
                      tr['inspector.upgraded'] if confirmed else None)
        if model.update:
            available = tr['inspector.build'] if target and target == version else target or tr['inspector.unknown']
            self._version(layout, tr['inspector.available'], available,
                          'current' if role == 'outdated' and target else 'body')
        if ignored or problem:
            layout.addWidget(WrappedLabel(problem or tr['version.updates_ignored'], 'caption'))

    def _version(self, layout, caption, value, role='body', icon=None, tip=None):
        line = QHBoxLayout()
        line.setSpacing(6)
        label = QLabel(caption)
        label.setProperty('detail', 'caption')
        version = FitWrappedLabel(value, role)
        version.setObjectName('inspector_version')
        if self.fontMetrics().horizontalAdvance(caption + str(value)) > 218:
            layout.addWidget(label)
        else:
            line.addWidget(label, 0, Qt.AlignTop)
        if icon:
            tip = tip or self.i18n['inspector.unverified' if role == 'uncertain' else 'inspector.' + role]
            version.setToolTip(tip)
            version.setAccessibleDescription(tip)
            glyph = QLabel()
            glyph.setToolTip(tip)
            glyph.setObjectName('version_status')
            glyph.setAccessibleName(tip)
            version.setParent(layout.parentWidget())
            version.ensurePolished()
            line_height = version.fontMetrics().height()
            size = max(18, line_height)
            glyph.setFixedSize(size, size)
            glyph.setAlignment(Qt.AlignCenter)
            glyph.setPixmap(self._glyph(icon, self.colors[role], size))
            line.addWidget(glyph, 0, Qt.AlignTop)
        line.addWidget(version, 1)
        layout.addLayout(line)
