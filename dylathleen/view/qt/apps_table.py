import os
from html import escape
from logging import Logger
from typing import Iterable, List, Optional

from PyQt5.QtCore import QEvent, QRectF, QItemSelectionModel, Qt, QSize, QSignalBlocker, QTimer, pyqtSignal
from PyQt5.QtGui import QFontMetrics, QContextMenuEvent, QPixmap, QIcon, QCursor, QPainter, QPainterPath, QPalette, QPen
from PyQt5.QtWidgets import QAbstractItemView, QApplication, QTableView, QMenu, QToolButton, QWidget, \
    QStyle, QStyleOptionToolButton, QHeaderView, QLabel, QHBoxLayout, QSizePolicy

from dylathleen.api.abstract.cache import MemoryCache
from dylathleen.api.abstract.model import PackageStatus
from dylathleen.commons.regex import RE_URL
from dylathleen.stylesheet import LIGHT
from dylathleen.view.qt.components import IconButton, QCustomMenuAction, QCustomToolbar
from dylathleen.view.qt.package_actions import detail_actions, inspector_actions, installation_action, menu_actions, \
    select_uninstall_targets, select_upgrade_targets
from dylathleen.view.qt.package_table_delegate import ElidedLabel, PackageTableDelegate, UpgradeToggleButton
from dylathleen.view.qt.package_table_model import PackageColumn, PackageTableModel, can_mark_update, is_installed_runtime
from dylathleen.view.qt.package_type_list import BACKEND_GLYPHS, package_type_icon
from dylathleen.view.qt.qt_utils import emphasize_font
from dylathleen.view.qt.runtime_usage import (DEPENDENCY_GLYPHS, DependencyCountButton, RuntimeUsage, dependency_count_label,
                                             dependency_directions, dependency_links, dependency_object_name)
from dylathleen.view.qt.thread import URLFileDownloader
from dylathleen.view.qt.view_model import PackageKey, PackageView
from dylathleen.view.qt.workspace_icons import glyph_icon
from dylathleen.view.util import resource


class UninstallButton(QToolButton):
    def paintEvent(self, event):
        option = QStyleOptionToolButton()
        self.initStyleOption(option)
        option.icon = QIcon()
        painter = QPainter(self)
        self.style().drawComplexControl(QStyle.CC_ToolButton, option, painter, self)
        # Keep the half-pixel origin when the button and glyph have different parity.
        target = QRectF(0, 0, self.iconSize().width(), self.iconSize().height())
        target.moveCenter(QRectF(self.rect()).center())
        mode = QIcon.Normal if self.isEnabled() else QIcon.Disabled
        pixmap = self.icon().pixmap(self.window().windowHandle(), self.iconSize() * 2, mode)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        painter.drawPixmap(target, pixmap, QRectF(pixmap.rect()))


class RuntimePinButton(QToolButton):
    def __init__(self, pinned, action_label, tooltip, callback):
        super().__init__()
        self.pinned = pinned
        self.setObjectName('flatpak_pin')
        self.setAccessibleName(action_label)
        self.setToolTip(tooltip)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setFixedSize(26, 26)
        self.clicked.connect(callback)

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.translate(self.width() / 2, self.height() / 2)
        side = min(20, self.width() - 4, self.height() - 4)
        painter.scale(side / 24, side / 24)
        color = self.palette().color(QPalette.ButtonText)
        painter.setPen(QPen(color, 1.8, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        painter.save()
        painter.rotate(35)
        head = QPainterPath()
        head.moveTo(-5, -9)
        head.lineTo(5, -9)
        head.lineTo(3, -6)
        head.lineTo(3, -1)
        head.lineTo(6, 2)
        head.lineTo(6, 3)
        head.lineTo(-6, 3)
        head.lineTo(-6, 2)
        head.lineTo(-3, -1)
        head.lineTo(-3, -6)
        head.closeSubpath()
        if self.pinned:
            painter.fillPath(head, color)
        painter.drawPath(head)
        painter.drawLine(0, 3, 0, 10)
        painter.restore()
        if not self.pinned:
            painter.drawLine(-9, -9, 9, 9)


class PackageTableLayout(QTableView):
    MIN_FULL_WIDTH = 620
    DEFAULT_ICON_SIZE = QSize(16, 16)
    ICON_COLUMN_WIDTH = 24
    LAUNCH_COLUMN_WIDTH = 28
    FIXED_COLUMNS = {PackageColumn.ICON: ICON_COLUMN_WIDTH, PackageColumn.LAUNCH: LAUNCH_COLUMN_WIDTH,
                     PackageColumn.INSTALLED: 24}
    ROW_ACTION_COLUMNS = (PackageColumn.INSTALLATION, PackageColumn.ACTIONS)
    CONTROL_COLUMNS = (PackageColumn.INSTALLATION, PackageColumn.ACTIONS, PackageColumn.UPDATES)
    TEXT_COLUMNS = (PackageColumn.DESCRIPTION, PackageColumn.PUBLISHER, PackageColumn.VERSION, PackageColumn.NAME)
    TEXT_WIDTH_LIMITS = {PackageColumn.PUBLISHER: 0.12, PackageColumn.VERSION: 0.22, PackageColumn.NAME: 0.18}

    def configure_grid(self):
        self.setObjectName('table_packages')
        self._headings = {}
        self.setShowGrid(False)
        self.setAlternatingRowColors(True)
        self.verticalHeader().setVisible(False)
        self.verticalHeader().setDefaultSectionSize(38)
        self.description_color = None
        header = self.horizontalHeader()
        header.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        header.setTextElideMode(Qt.ElideRight)
        header.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Preferred)
        header.setMinimumSectionSize(self.ICON_COLUMN_WIDTH)
        header.setSectionResizeMode(QHeaderView.Fixed)
        for column, width in self.FIXED_COLUMNS.items():
            header.resizeSection(column, width)

    def fit_grid(self):
        minimums, preferred = self._column_hints
        header = self.horizontalHeader()
        columns = tuple(column for column in PackageColumn if not self.isColumnHidden(column))
        # Hidden sections report a zero hint. Measure after the page sets
        # visibility, reserving arrow space even in relevance order.
        if self._headings.keys() != set(columns):
            shown = header.isSortIndicatorShown()
            header.setSortIndicatorShown(True)
            self._headings = {col: header.sectionSizeHint(col) for col in columns}
            header.setSortIndicatorShown(shown)
        available = self.viewport().width()
        if available <= 0:
            return
        # Keep the same gutter on a short last page without adding a disabled scrollbar.
        if (self._page_capacity * self.verticalHeader().defaultSectionSize() > self.viewport().height()
                and not self.verticalScrollBar().isVisible()):
            available -= self.verticalScrollBar().sizeHint().width()
        widths = {}
        for column in columns:
            cap = int(available * self.TEXT_WIDTH_LIMITS.get(column, 1))
            widths[column] = max(minimums[column], min(preferred[column], cap))
            if column not in self.FIXED_COLUMNS:
                widths[column] = max(widths[column], self._headings[column])

        overflow = sum(widths.values()) - available
        # A long translated heading may still overflow after the text columns
        # reach their minimum. Let the header elide without shrinking row controls.
        for column in (*self.TEXT_COLUMNS, PackageColumn.TYPE, *self.CONTROL_COLUMNS):
            if overflow <= 0:
                break
            if column in widths:
                reduction = min(overflow, widths[column] - minimums[column])
                widths[column] -= reduction
                overflow -= reduction
        if overflow < 0 and PackageColumn.DESCRIPTION in widths:
            widths[PackageColumn.DESCRIPTION] -= overflow

        for column, width in widths.items():
            if header.sectionSize(column) != width:
                header.resizeSection(column, width)


class PackagesTable(PackageTableLayout):
    activePackageChanged = pyqtSignal()
    activePackageUpdated = pyqtSignal()

    def __init__(self, parent: QWidget, icon_cache: MemoryCache, download_icons: bool, logger: Logger):
        super().__init__(parent)
        self.window = parent
        self.i18n = self.window.i18n
        self.download_icons = download_icons
        self.logger = logger
        self._table_model = PackageTableModel(self.i18n, self)
        self.setModel(self._table_model)
        self.setItemDelegate(PackageTableDelegate(self))
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setTabKeyNavigation(False)
        self.configure_grid()
        self.setSelectionBehavior(QTableView.SelectRows)
        self.setSelectionMode(QTableView.ExtendedSelection)
        self._show_marks = False
        self._active_key: Optional[PackageKey] = None
        self._active_column = PackageColumn.NAME
        self.selectionModel().currentChanged.connect(self._remember_active_package)
        self.selectionModel().selectionChanged.connect(self._remember_active_package)
        self.hideColumn(PackageColumn.UPDATES)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Preferred)
        self.horizontalScrollBar().setCursor(QCursor(Qt.PointingHandCursor))
        self.verticalScrollBar().setCursor(QCursor(Qt.PointingHandCursor))

        self._icon_downloaders: set[URLFileDownloader] = set()
        self.icon_cache = icon_cache
        self.placeholder_icon = QIcon(resource.get_path('img/application-placeholder.svg'))
        self.theme_buttons(LIGHT)
        self._column_hints = None
        self._headings = {}
        self._column_context = None
        self._measurement_rows = ()
        self._page_capacity = 0
        self._rows_dirty = False
        self._scroll_anchor = None
        self._current_page = 0
        self._column_timer = QTimer(self, singleShot=True)
        self._column_timer.timeout.connect(self._fit_columns)
        self._column_timer.start(0)

    def active_package(self) -> Optional[PackageView]:
        current = self.currentIndex()
        if current.isValid() and self.selectionModel().isSelected(current):
            return current.data(PackageTableModel.PackageRole)

    def restore_active_package(self, row, column):
        self._active_key = row.key
        self._active_column = PackageColumn.__members__.get(str(column), PackageColumn.NAME)

    def selected_packages(self):
        return tuple(self._table_model.package_at(index.row()) for index in
                     sorted(self.selectionModel().selectedRows(), key=lambda i: i.row()))

    def marked_updates(self):
        if not self.isColumnHidden(PackageColumn.UPDATES) and not getattr(self.window, 'search_performed', False):
            return tuple(row for row in self._measurement_rows if row.update_checked)
        return ()

    def batch(self, context=None):
        rows = self.selected_packages()
        if len(rows) > 1:
            return rows, False
        elif self._show_marks or context is not None:
            rows = self.marked_updates()
            if len(rows) > 1 and (context is None or any(row is context for row in rows)):
                return rows, True
        return (), False

    def batch_actions(self, rows, marks):
        # Freeze the scope of the menu. Recheck both the selection and eligibility on activation.
        targets = select_upgrade_targets(rows, explicit_package=not marks)
        removals = () if marks else select_uninstall_targets(rows)
        markable = tuple(row for row in rows if can_mark_update(row))

        def still_selected():
            current = self.marked_updates() if marks else self.selected_packages()
            return self.isEnabled() and tuple(map(id, current)) == tuple(map(id, rows))

        def run():
            current = select_upgrade_targets(rows, explicit_package=not marks)
            if still_selected() and tuple(map(id, current)) == tuple(map(id, targets)):
                self.window._start_upgrade(rows, explicit_package=not marks)

        def set_marks(checked):
            if not still_selected():
                return
            if marks:
                for row in rows:
                    row.update_checked = False
                model = self._table_model
                model.dataChanged.emit(model.index(0, PackageColumn.UPDATES),
                                       model.index(model.rowCount() - 1, PackageColumn.UPDATES), [Qt.CheckStateRole])
                self._show_marks = False
                self.clearSelection()
            else:
                for row in rows:
                    index = self._table_model.index(self._table_model.row_for(row), PackageColumn.UPDATES)
                    self._table_model.setData(index, Qt.Checked if checked else Qt.Unchecked, Qt.CheckStateRole)
            self.window.update_bt_upgrade()
            self.activePackageUpdated.emit()

        if targets:
            yield 'upgrade', self.i18n['batch.upgrade'].format(len(targets)), 'circle-arrow-up', run
        if removals:
            def uninstall():
                if still_selected() and tuple(map(id, select_uninstall_targets(rows))) == tuple(map(id, removals)):
                    self.window.begin_uninstall_selected(removals)

            yield 'uninstall', self.i18n['batch.uninstall'].format(len(removals)), 'trash-2', uninstall
        if not marks and not self.isColumnHidden(PackageColumn.UPDATES):
            unchecked = sum(not row.update_checked for row in markable)
            if unchecked:
                yield 'mark', self.i18n['batch.mark'].format(unchecked), 'circle-check', lambda: set_marks(True)
        checked = len(rows) if marks else sum(row.update_checked for row in markable)
        if checked and not self.isColumnHidden(PackageColumn.UPDATES):
            yield 'clear', self.i18n['batch.clear'].format(checked), 'list', lambda: set_marks(False)

    def mousePressEvent(self, event):
        # A context click on another row must not replace the user's multi-selection.
        if event.button() == Qt.RightButton and len(self.selectionModel().selectedRows()) > 1:
            event.accept()
            return
        super().mousePressEvent(event)

    def _remember_active_package(self):
        self._show_marks = False
        pkg = self.active_package()
        self._active_key = pkg.key if pkg is not None else None
        if pkg is not None:
            self._active_column = self.currentIndex().column()
        self.activePackageChanged.emit()

    def retain_active_package(self, packages: Iterable[PackageView]):
        if self._active_key is not None and not any(pkg.key == self._active_key for pkg in packages):
            self._active_key = None

    def replace_active_package_key(self, old_key: PackageKey, new_key: PackageKey):
        if self._active_key == old_key:
            self._active_key = new_key

    def has_any_settings(self, pkg: PackageView):
        return any(menu_actions(pkg, self.i18n))

    def contextMenuEvent(self, event):
        keyboard = event.reason() == QContextMenuEvent.Keyboard
        index = self.currentIndex() if keyboard else self.indexAt(event.pos())
        position = None if keyboard else event.globalPos()
        if self._show_context_menu(index, position):
            event.accept()
        else:
            super().contextMenuEvent(event)

    def keyPressEvent(self, event):
        index = self.currentIndex()
        if (event.key() == Qt.Key_Menu or (event.key() == Qt.Key_F10 and event.modifiers() == Qt.ShiftModifier)):
            if self._show_context_menu(index):
                event.accept()
                return
        elif event.key() == Qt.Key_Space and event.modifiers() == Qt.NoModifier:
            pkg = index.data(PackageTableModel.PackageRole)
            if pkg is not None and self._mark_update(pkg, not pkg.update_checked):
                event.accept()
                return
        super().keyPressEvent(event)

    def _show_context_menu(self, index, position=None):
        pkg = index.data(PackageTableModel.PackageRole)
        if pkg is None or not self.isEnabled():
            return False
        rows, marks = self.batch(pkg)
        if position is None:
            self.scrollTo(index)
            position = self.viewport().mapToGlobal(self.visualRect(index).bottomLeft())
        return self.show_pkg_actions(pkg, position, batch=(rows, marks), context=True)

    def show_pkg_actions(self, pkg: PackageView, position=None, *, batch=((), False), context=False):
        menu_row = QMenu()
        menu_row.setSizePolicy(QSizePolicy.MinimumExpanding, QSizePolicy.Preferred)
        menu_row.setObjectName('app_actions')
        menu_row.setCursor(QCursor(Qt.PointingHandCursor))

        names = {'history': 'app_history', 'downgrade': 'app_downgrade',
                 'ignore_updates': 'ignore_updates', 'revert_ignore_updates': 'revert_ignore_updates'}
        rows, marks = batch
        if rows:
            for name, label, glyph, callback in self.batch_actions(rows, marks):
                menu_row.addAction(QCustomMenuAction(menu_row, label, callback, 'batch_' + name,
                                                     glyph_icon(glyph, self.colors['muted'])))
            actions = ()
        else:
            actions = inspector_actions(pkg, self.i18n) if context else menu_actions(pkg, self.i18n)
        for item in actions:
            icon = glyph_icon(item.glyph, self.colors['muted'])
            if item.icon_path:
                if item.icon_path == pkg.model.get_type_icon_path():
                    icon = self.cache_type_icon.get(pkg.model.get_type(), icon)
                else:
                    custom = QIcon(item.icon_path)
                    if not custom.isNull():
                        icon = custom
            menu_row.addAction(QCustomMenuAction(parent=menu_row, label=item.label, tooltip=item.tooltip,
                                                 icon=icon,
                                                 button_name=names.get(item.id),
                                                 action=lambda op=item: op.run(self.window, pkg)))

        if not menu_row.actions():
            return False
        for action in menu_row.actions():
            action.triggered.connect(action.button.click)
        menu_row.adjustSize()
        menu_row.exec_(position if position is not None else QCursor.pos())
        return True

    def update_package(self, pkg: PackageView):
        row = self._table_model.row_for(pkg)
        if row >= 0:
            if self._column_hints is not None:
                self._reserve_controls((pkg,), self._column_hints[0])
            previous = QApplication.focusWidget()
            column = next((col for col in PackageColumn if self._editor_contains(row, col, previous)), None)
            button_name = previous.objectName() if column is not None else ''
            self._update_row(row)
            self._schedule_layout()
            if column is not None:
                editor = self.indexWidget(self._table_model.index(row, column))
                button = editor.findChild(QToolButton, button_name) if editor is not None else None
                if button is not None and button.isEnabled():
                    button.setFocus(Qt.OtherFocusReason)
                else:
                    self.setFocus(Qt.OtherFocusReason)
            if self.download_icons and self._should_download_icon(pkg):
                downloader = self._start_file_downloader(max_workers=1, max_downloads=1)
                downloader.get(pkg.model.icon_url, (pkg, pkg.model))

    def _editor_contains(self, row, column, widget):
        editor = self.indexWidget(self._table_model.index(row, column))
        return editor is not None and widget is not None and editor.isAncestorOf(widget)

    def _update_pkg_icon(self, url: str, content: Optional[bytes], target):
        pkg, model = target
        row = self._table_model.row_for(pkg)
        if not self.download_icons or not content or row < 0 or pkg.model is not model or model.icon_url != url:
            return

        icon_data = self.icon_cache.get(url)
        if not icon_data:
            pixmap = QPixmap()
            if not pixmap.loadFromData(content):
                return
            icon_data = {'icon': QIcon(pixmap), 'bytes': content}
            self.icon_cache.add(url, icon_data)

        label = self.indexWidget(self._table_model.index(row, PackageColumn.ICON))
        if label is not None:
            self._update_icon(label, icon_data['icon'])
            if self.active_package() is pkg:
                self.activePackageUpdated.emit()
        if model.supports_disk_cache() and icon_data['bytes']:
            path = model.get_disk_icon_path()
            if path and not os.path.exists(path):
                self.window.manager.cache_to_disk(pkg=model, icon_bytes=icon_data['bytes'], only_icon=True)

    @staticmethod
    def _should_download_icon(pkg):
        return bool(pkg.model.status == PackageStatus.READY and pkg.model.icon_url and RE_URL.match(pkg.model.icon_url))

    def scroll_anchor(self):
        # At the start of the list a refresh should show the new first row,
        # even if the old first row has moved to another page.
        if self._current_page or self.verticalScrollBar().value():
            return self._table_model.package_at(self.rowAt(0))

    def update_packages(self, pkgs: List[PackageView], update_check_enabled: bool = True, *,
                        page: Optional[int] = None, top: Optional[PackageView] = None):
        self._show_marks = False
        self._scroll_anchor = top
        self._current_page = page or 0
        if page is None:
            self.prepare_columns(pkgs, None, 0)
        # A page may hide the active package temporarily. Only user selection
        # and a change to the underlying list clear its saved key.
        with QSignalBlocker(self.selectionModel()):
            self._table_model.set_packages(pkgs, update_check_enabled)
            self.setEnabled(True)
            self.setColumnHidden(PackageColumn.UPDATES, not (pkgs and update_check_enabled))
            active_row = -1
            if self.download_icons:
                self._download_package_icons(pkgs)

            for row, pkg in enumerate(pkgs):
                self._update_row(row)
                if active_row < 0 and pkg.key == self._active_key:
                    active_row = row

            self.scrollToTop()
            if active_row >= 0:
                column = PackageColumn.NAME if self.isColumnHidden(self._active_column) else self._active_column
                index = self._table_model.index(active_row, column)
                self.selectionModel().setCurrentIndex(index, QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows)
        if not self.row_actions_visible():
            self.updateEditorGeometries()
        self._schedule_layout()

    def row_actions_visible(self) -> bool:
        return not any(self.isColumnHidden(column) for column in self.ROW_ACTION_COLUMNS)

    def set_row_actions_visible(self, visible: bool):
        """In the full view the inspector offers these operations. Launch and update marks stay."""
        focus = QApplication.focusWidget()
        for column in self.ROW_ACTION_COLUMNS:
            if self.isColumnHidden(column) == visible:
                self.setColumnHidden(column, not visible)
        # Hidden columns keep their editors. Qt hides their controls only at the next geometry pass.
        self.updateEditorGeometries()
        self._schedule_layout()
        if not visible and focus is not None and not focus.isVisible():
            self.setFocus(Qt.OtherFocusReason)

    def uses_cell_widget(self, index):
        column = index.column()
        if column in (PackageColumn.NAME, PackageColumn.INSTALLED):
            return False
        if column == PackageColumn.LAUNCH:
            pkg = index.data(PackageTableModel.PackageRole)
            return pkg is not None and pkg.model.installed and pkg.model.can_be_run()
        if column == PackageColumn.DESCRIPTION:
            pkg = index.data(PackageTableModel.PackageRole)
            return pkg is not None and (is_installed_runtime(pkg) or bool(dependency_directions(pkg.model)))
        if column == PackageColumn.UPDATES:
            return index.data(Qt.CheckStateRole) is not None
        return index.isValid()

    def create_cell_widget(self, index):
        column = index.column()
        pkg = index.data(PackageTableModel.PackageRole)
        if column == PackageColumn.ICON:
            return self._icon_widget(pkg)
        if column == PackageColumn.LAUNCH:
            return self._launch_widget(pkg)
        if column == PackageColumn.VERSION:
            return self._version_widget(pkg)
        if column == PackageColumn.DESCRIPTION:
            return self._dependency_widget(pkg, index.data(), index.data(Qt.ToolTipRole))
        if column == PackageColumn.PUBLISHER:
            return self._publisher_widget(pkg)
        if column == PackageColumn.TYPE:
            return self._type_widget(pkg, index)
        if column == PackageColumn.INSTALLATION:
            return self._installation_widget(pkg)
        if column == PackageColumn.ACTIONS:
            return self._actions_widget(pkg)
        if column == PackageColumn.UPDATES:
            toolbar = QCustomToolbar()
            toolbar.add_space()
            toolbar.add_widget(UpgradeToggleButton(pkg, self.i18n, lambda checked: self._mark_update(pkg, checked)))
            toolbar.add_space()
            return toolbar
        return None

    def _mark_update(self, pkg, checked):
        index = self._table_model.index(self._table_model.row_for(pkg), PackageColumn.UPDATES)
        if self.isEnabled() and self._table_model.setData(index, Qt.Checked if checked else Qt.Unchecked, Qt.CheckStateRole):
            self.window.update_bt_upgrade()
            self._show_marks = True
            self.activePackageUpdated.emit()
            return True
        return False

    def _update_row(self, row):
        for column in PackageColumn:
            index = self._table_model.index(row, column)
            if self.isPersistentEditorOpen(index):
                self.closePersistentEditor(index)
            if self.uses_cell_widget(index):
                self.openPersistentEditor(index)

        first = self._table_model.index(row, PackageColumn.ICON)
        last = self._table_model.index(row, PackageColumn.UPDATES)
        self._table_model.dataChanged.emit(first, last)

    def theme_buttons(self, colors):
        self.colors = colors
        self.cache_type_icon = {key: package_type_icon(key, '', colors) for key in BACKEND_GLYPHS}
        for label in self.viewport().findChildren(QLabel, 'backend_glyph'):
            icon = self.cache_type_icon.get(label.property('backend'))
            if icon:
                label.setPixmap(icon.pixmap(self.window.windowHandle(), self.DEFAULT_ICON_SIZE))
        self._button_icons = {
            'app_run': glyph_icon('play', colors['muted']),
            'bt_uninstall': glyph_icon('trash-2', colors['red'], self.DEFAULT_ICON_SIZE.width() * 2),
            **{dependency_object_name(direction): glyph_icon(glyph, colors['text'])
               for direction, glyph in DEPENDENCY_GLYPHS.items()},
        }
        for button in self.viewport().findChildren(QToolButton):
            icon = self._button_icons.get(button.objectName())
            if icon:
                button.setIcon(icon)

    def _gen_row_button(self, text: str, name: str, callback, tip: Optional[str] = None, button=None) -> QToolButton:
        col_bt = button if button is not None else (UninstallButton() if name == 'bt_uninstall' else QToolButton())
        col_bt.setAccessibleName(text)
        if name == 'bt_uninstall':
            text = ''
        else:
            col_bt.setProperty('text_only', 'true')
        if name in self._button_icons:
            col_bt.setIcon(self._button_icons[name])
            col_bt.setIconSize(self.DEFAULT_ICON_SIZE)
        col_bt.setObjectName(name)
        col_bt.setCursor(QCursor(Qt.PointingHandCursor))
        col_bt.setText(text)
        col_bt.setFocusPolicy(Qt.StrongFocus)
        if callback is not None:
            col_bt.clicked.connect(callback)

        if tip:
            col_bt.setToolTip(tip)

        return col_bt

    def _installation_widget(self, pkg: PackageView):
        toolbar = QCustomToolbar(alignment=Qt.AlignCenter)

        action = installation_action(pkg, self.i18n)
        if action:
            toolbar.add_widget(self._gen_row_button(text=action.label, name='bt_' + action.id,
                                                    callback=lambda: action.run(self.window, pkg), tip=action.tooltip))
        return toolbar

    def _type_widget(self, pkg: PackageView, index):
        package_type = pkg.model.get_type()
        icon = self.cache_type_icon.get(package_type)
        if icon is None:
            icon = package_type_icon(package_type, pkg.model.get_type_icon_path(), self.colors)
            self.cache_type_icon[package_type] = icon

        col_type_icon = QLabel()
        col_type_icon.setObjectName('backend_glyph')
        col_type_icon.setProperty('backend', package_type)
        col_type_icon.setProperty('icon', 'true')
        col_type_icon.setAlignment(Qt.AlignCenter)
        col_type_icon.setSizePolicy(QSizePolicy.MinimumExpanding, QSizePolicy.Preferred)
        col_type_icon.setPixmap(icon.pixmap(self.window.windowHandle(), self.DEFAULT_ICON_SIZE))
        col_type_icon.setAccessibleName(index.data(Qt.AccessibleTextRole))
        col_type_icon.setToolTip(index.data(Qt.ToolTipRole))
        return col_type_icon

    def _version_details(self, pkg: PackageView):
        text = str(pkg.model.version or '?')
        style = None
        if pkg.model.version:
            tooltip = self.i18n['version.installed'] if pkg.model.installed else self.i18n['version']
        else:
            tooltip = self.i18n['version.unknown']

        if pkg.model.installed and pkg.model.update and not pkg.model.is_update_ignored():
            style = 'update'
            tooltip = pkg.model.get_update_tip() or self.i18n['version.installed_outdated']

        if pkg.model.installed and pkg.model.is_update_ignored():
            style = 'ignored'
            tooltip = self.i18n['version.updates_ignored']

        if pkg.model.installed and pkg.model.update and not pkg.model.is_update_ignored() and pkg.model.version and pkg.model.latest_version and pkg.model.version != pkg.model.latest_version:
            tooltip = f"{tooltip} ({self.i18n['version.installed']}: {pkg.model.version}  |  " \
                      f"{self.i18n['version.latest']}: {pkg.model.latest_version})"
            text = f"{text} > {pkg.model.latest_version}"

        if pkg.model.update and not pkg.model.is_update_ignored():
            preview = pkg.model.update_version_label(self.i18n)
            if preview:
                text = preview
                tooltip = preview

        check_message = pkg.model.get_update_check_message()
        if check_message:
            tooltip = f'{tooltip}\n{check_message}'
            status = pkg.model.get_update_check_label()
            if status and not pkg.model.version:
                text = status
            else:
                text = f'{text}\n{status or check_message}'

        if is_installed_runtime(pkg):
            model = pkg.model
            if model.branch:
                branch = self.i18n['flatpak.runtime.branch'].format(model.branch)
                if text == '?':
                    text = branch
                elif text != model.branch:
                    text = f'{text} · {branch}'
            if model.ref:
                tooltip = f'{tooltip}\n{model.ref}'
        return text, tooltip, style

    def _version_widget(self, pkg: PackageView):
        text, tooltip, style = self._version_details(pkg)
        label_version = ElidedLabel(text)
        label_version.setObjectName('app_version')
        label_version.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        label_version.setTextFormat(Qt.PlainText)
        label_version.setMinimumWidth(0)

        item = QWidget()
        item.setProperty('container', 'true')
        item.setLayout(QHBoxLayout())
        item.layout().setContentsMargins(2, 0, 2, 0)
        item.layout().setSpacing(8)
        item.layout().addWidget(label_version, 1)

        if style:
            label_version.setProperty(style, 'true')
        if is_installed_runtime(pkg):
            model = pkg.model
            action = model.pin_action()
            if action:
                state = self.i18n['flatpak.pin.active' if model.pin_rules else 'flatpak.pin.inactive']
                label = self.i18n[action.i18n_label_key]
                button = RuntimePinButton(bool(model.pin_rules), label,
                                          '\n'.join([state, label, model.installation, *model.pin_rules]),
                                          lambda: self.window.begin_execute_custom_action(pkg, action))
                item.layout().addWidget(button, 0, Qt.AlignRight | Qt.AlignVCenter)
            elif model.ref:
                item.layout().addWidget(self._runtime_status('flatpak.pin.unknown'))

        label_version.setToolTip(tooltip)
        item.setToolTip(tooltip)
        return item

    def application_icon(self, pkg: PackageView):
        model = pkg.model
        if model.installed and model.supports_disk_cache():
            path = model.get_disk_icon_path()
            if path and path not in (model.get_default_icon_path(), model.get_type_icon_path()):
                icon = self._read_cached_icon(path, model.icon_url)
                if icon is not None:
                    return icon

        icon_data = self.icon_cache.get(model.icon_url) if model.icon_url else None
        return icon_data['icon'] if icon_data else self.placeholder_icon

    def _read_cached_icon(self, path, url):
        icon_bytes = None
        if os.path.isabs(path):
            try:
                if not os.path.isfile(path):
                    return None
                with open(path, 'rb') as f:
                    icon_bytes = f.read()
            except OSError:
                return None
            pixmap = QPixmap()
            if not pixmap.loadFromData(icon_bytes):
                return None
            icon = QIcon(pixmap)
        else:
            icon = QIcon.fromTheme(path)
            if icon.isNull():
                return None

        if url:
            self.icon_cache.add_non_existing(url, {'icon': icon, 'bytes': icon_bytes})
        return icon

    def _icon_widget(self, pkg: PackageView):
        label = QLabel()
        label.setAlignment(Qt.AlignCenter)
        self._update_icon(label, self.application_icon(pkg))
        return label

    def _update_icon(self, label: QLabel, icon: QIcon):
        pixmap = icon.pixmap(self.window.windowHandle(), self.DEFAULT_ICON_SIZE)
        if pixmap.isNull():
            pixmap = self.placeholder_icon.pixmap(self.window.windowHandle(), self.DEFAULT_ICON_SIZE)
        label.setPixmap(pixmap)

    def _runtime_status(self, key):
        # Both unknown states can coexist. Let their text yield before scrolling controls off screen.
        label = ElidedLabel(self.i18n[key])
        label.setMinimumWidth(54)
        label.setToolTip(label.text())
        return label

    def _dependency_widget(self, pkg, description, tooltip):
        model = pkg.model
        item = ElidedLabel()
        item.setObjectName('app_description')
        item.setTextFormat(Qt.PlainText)
        item.setText(description)
        item.setToolTip(tooltip or '')
        item.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        item.setMinimumWidth(0)
        item.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)

        toolbar = QCustomToolbar(spacing=8, alignment=Qt.AlignVCenter)
        toolbar.layout().addWidget(item, 1)
        directions = dependency_directions(model)
        if not directions and is_installed_runtime(pkg) and model.dependents is None:
            toolbar.add_widget(self._runtime_status('flatpak.runtime.unknown'))
        if directions:
            counts = {direction: len(dependency_links(model, direction)) for direction in directions}
            digits = '0' * max(len(str(count)) for count in counts.values())
            width = self.fontMetrics().horizontalAdvance(': ' + digits) + self.DEFAULT_ICON_SIZE.width() + 20
            toolbar.setMinimumWidth(len(directions) * (width + toolbar.layout().spacing()))
        for direction in directions:
            label = dependency_count_label(self.i18n, model, direction)
            details = [label, f"{getattr(model, 'ref', None) or model.name} ({getattr(model, 'installation', 'system')})"]
            if getattr(model, 'extension_parents', None) and direction == 'used_by':
                details.extend([self.i18n['flatpak.runtime.parents'], *model.extension_parents])
            button = self._gen_row_button(label, dependency_object_name(direction), None, '\n'.join(details),
                                          button=DependencyCountButton(width))
            button.clicked.connect(lambda _, anchor=button, selected=direction: self._show_dependency_links(pkg, anchor, selected))
            button.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
            button.setText(f': {counts[direction]}')
            button.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
            toolbar.add_widget(button)
        toolbar.setMinimumHeight(toolbar.sizeHint().height())
        return toolbar

    def _show_dependency_links(self, pkg, button, direction):
        inspector = self.window.inspector
        if inspector.isVisible():
            index = self.indexAt(button.mapTo(self.viewport(), button.rect().center()))
            if index.isValid():
                self.selectionModel().setCurrentIndex(index, QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows)
                inspector.show_runtime_usage(direction)
        else:
            RuntimeUsage(pkg.model, self.i18n, direction=direction, parent=self.window, popup=True).show_near(button)

    def _publisher_widget(self, pkg: PackageView):
        item = QCustomToolbar(spacing=4, alignment=Qt.AlignVCenter)
        item.layout().setContentsMargins(2, 0, 2, 0)
        publisher = (pkg.model.get_publisher() or '').strip()
        lb_name = ElidedLabel(publisher or self.i18n['unknown'])
        lb_name.setObjectName('app_publisher')
        lb_name.setTextFormat(Qt.PlainText)
        if not publisher and not pkg.model.installed:
            lb_name.setProperty('publisher_known', 'false')
        lb_name.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Preferred)
        item.layout().addWidget(lb_name)

        if publisher:
            lb_name.setToolTip(f"{self.i18n['publisher'].capitalize()}: {escape(publisher)}")
            if pkg.model.is_trustable():
                lb_verified = QLabel()
                lb_verified.setObjectName('icon_publisher_verified')
                lb_verified.setCursor(QCursor(Qt.WhatsThisCursor))
                lb_verified.setToolTip(self.i18n['publisher.verified'].capitalize())
                item.layout().addWidget(lb_verified, 0, Qt.AlignVCenter)
        item.layout().addStretch()

        return item

    def _launch_widget(self, pkg: PackageView):
        button = QToolButton()
        button.setObjectName('app_run')
        button.setIcon(self._button_icons['app_run'])
        button.setIconSize(self.DEFAULT_ICON_SIZE)
        button.setFixedSize(26, 26)
        button.setCursor(Qt.PointingHandCursor)
        button.setFocusPolicy(Qt.StrongFocus)
        button.setToolTip(self.i18n['action.run.tooltip'])
        button.setAccessibleName(f"{self.i18n['table.packages.launch']} — {pkg.name}")
        button.clicked.connect(lambda: self.window.begin_launch_package(pkg))

        toolbar = QCustomToolbar(alignment=Qt.AlignCenter)
        toolbar.add_widget(button)
        return toolbar

    def _actions_widget(self, pkg: PackageView):
        toolbar = QCustomToolbar(spacing=4, alignment=Qt.AlignCenter)
        toolbar.setObjectName('app_actions')

        if pkg.model.installed:
            def handle_custom_actions():
                self.show_pkg_actions(pkg)

            bt = IconButton(i18n=self.i18n, action=handle_custom_actions, tooltip=self.i18n['action.settings.tooltip'])
            bt.setObjectName('app_actions')
            bt.setAccessibleName(self.i18n['action.settings.tooltip'])
            bt.setFocusPolicy(Qt.StrongFocus)
            bt.setEnabled(self.has_any_settings(pkg))
            bt.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
            toolbar.layout().addWidget(bt)

        for item, available in reversed(list(detail_actions(pkg, self.i18n))):
            bt = IconButton(i18n=self.i18n, tooltip=item.tooltip,
                            action=lambda checked=False, op=item: op.run(self.window, pkg))
            bt.setObjectName('app_' + item.id)
            bt.setAccessibleName(item.tooltip)
            bt.setFocusPolicy(Qt.StrongFocus)
            bt.setEnabled(available)
            if not available and item.id == 'screenshots':
                bt.setProperty('_enabled', 'false')
            bt.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
            toolbar.layout().addWidget(bt)

        return toolbar

    def viewportEvent(self, event):
        result = super().viewportEvent(event)
        if event.type() == QEvent.Resize and hasattr(self, '_column_timer'):
            self._column_timer.start(0)
        return result

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() in (QEvent.FontChange, QEvent.StyleChange) and hasattr(self, '_column_timer'):
            self._column_hints = None
            self._headings = {}
            self._schedule_layout()

    def _schedule_layout(self):
        self._rows_dirty = True
        self._column_timer.start(0)

    def _fit_row_heights(self):
        default_height = self.verticalHeader().defaultSectionSize()
        for row in range(self._table_model.rowCount()):
            height = default_height
            columns = self.CONTROL_COLUMNS
            pkg = self._table_model.package_at(row)
            if is_installed_runtime(pkg):
                columns += (PackageColumn.VERSION,)
            if is_installed_runtime(pkg) or dependency_directions(pkg.model):
                columns += (PackageColumn.DESCRIPTION,)
            for column in columns:
                editor = self.indexWidget(self._table_model.index(row, column))
                if editor is not None:
                    height = max(height, editor.minimumHeight(), editor.sizeHint().height())
            if self.rowHeight(row) != height:
                self.setRowHeight(row, height)

    def prepare_columns(self, rows, context, limit):
        """Measure the full selection once, independently of page order and row editors."""
        self._measurement_rows = rows
        capacity = min(limit, len(rows)) if limit > 0 else len(rows)
        if context is None or self._column_context != context or not rows:
            self._column_hints = None
            self._page_capacity = 0
        self._page_capacity = max(capacity, self._page_capacity)
        self._column_context = context if rows else None
        if self._column_hints is None:
            self._column_hints = self._measure_columns()
        else:
            self._reserve_controls(rows, self._column_hints[0])

    def _width_context(self):
        _, filters = self._column_context
        return [self.i18n.current_key, self.font().toString(), filters.type, filters.only_apps,
                filters.only_installed, filters.only_updates, filters.only_verified]

    def column_preferences(self):
        if self._column_context is not None and self._column_hints is not None:
            preferred = self._column_hints[1]
            return {'context': self._width_context(),
                    'updates': not self.isColumnHidden(PackageColumn.UPDATES),
                    'height': self.rowHeight(0),
                    'minimums': {col.name: self._column_hints[0][col] for col in PackageColumn},
                    'preferred': {col.name: preferred[col] for col in self.TEXT_WIDTH_LIMITS}}

    def restore_column_preferences(self, saved):
        if not isinstance(saved, dict) or saved.get('context') != self._width_context():
            return
        widths = saved.get('preferred')
        if isinstance(widths, dict):
            for col in self.TEXT_WIDTH_LIMITS:
                width = widths.get(col.name)
                if type(width) is int and 0 < width <= 16777215:
                    self._column_hints[1][col] = width

    def _measure_columns(self):
        header = self.horizontalHeader()
        minimums = {col: header.minimumSectionSize() for col in PackageColumn}
        minimums.update(self.FIXED_COLUMNS)
        preferred = dict(minimums)
        font = self.font()
        regular = QFontMetrics(font)
        emphasize_font(font)
        bold = QFontMetrics(font)
        for row in self._measurement_rows:
            model = row.model
            name = model.get_display_name().strip() or '...'
            preferred[PackageColumn.NAME] = max(preferred[PackageColumn.NAME], bold.horizontalAdvance(name) + 20)
            publisher = (model.get_publisher() or '').strip() or self.i18n['unknown']
            verified = 20 if model.is_trustable() else 0
            preferred[PackageColumn.PUBLISHER] = max(preferred[PackageColumn.PUBLISHER],
                                                     regular.horizontalAdvance(publisher) + 4 + verified)
            text, _, style = self._version_details(row)
            metrics = bold if style == 'update' else regular
            width = max(metrics.horizontalAdvance(line) for line in text.split('\n')) + 4
            if is_installed_runtime(row):
                if model.pin_action():
                    width += 8 + 26
                elif model.ref:
                    width += 8 + 54
            preferred[PackageColumn.VERSION] = max(preferred[PackageColumn.VERSION], width)
        self._measured_controls = set()
        self._reserve_controls(self._measurement_rows, minimums)
        return minimums, preferred

    def _reserve_controls(self, rows, minimums):
        # A refresh can introduce a new action or runtime. Only increase the
        # safety minimum for a new control, without refitting text to new data.
        samples = {}
        for row in rows:
            model = row.model
            if is_installed_runtime(row):
                samples[PackageColumn.VERSION, bool(model.pin_action()), bool(model.ref)] = row
            directions = dependency_directions(model)
            if directions or is_installed_runtime(row):
                counts = tuple(len(dependency_links(model, direction)) for direction in directions)
                samples[PackageColumn.DESCRIPTION, counts] = row
            action = installation_action(row, self.i18n)
            if action:
                samples[PackageColumn.INSTALLATION, action.label] = row
            samples[PackageColumn.ACTIONS, model.installed] = row

        for key, row in samples.items():
            if key in self._measured_controls:
                continue
            self._measured_controls.add(key)
            column = key[0]
            if column == PackageColumn.DESCRIPTION:
                widget = self._dependency_widget(row, '', '')
            elif column == PackageColumn.VERSION:
                widget = self._version_widget(row)
            elif column == PackageColumn.INSTALLATION:
                widget = self._installation_widget(row)
            else:
                widget = self._actions_widget(row)
            widget.setParent(self.viewport())
            widget.ensurePolished()
            hint = widget.minimumSizeHint() if column in self.TEXT_COLUMNS else widget.sizeHint()
            minimums[column] = max(minimums[column], hint.width(), widget.minimumWidth())
            widget.setParent(None)
            widget.deleteLater()

    def _fit_columns(self):
        if self._rows_dirty:
            self._rows_dirty = False
            self._fit_row_heights()
        if self._column_hints is None:
            self._column_hints = self._measure_columns()
        self.fit_grid()
        # After the model reset Qt has to lay out the rows and scrollbar first.
        if self._scroll_anchor is not None:
            row = self._table_model.row_for(self._scroll_anchor)
            self._scroll_anchor = None
            if row >= 0:
                self.scrollTo(self._table_model.index(row, PackageColumn.NAME), QAbstractItemView.PositionAtTop)

    def _start_file_downloader(self, max_workers: int = 50, max_downloads: int = -1) -> URLFileDownloader:
        downloader = URLFileDownloader(logger=self.logger, max_workers=max_workers, max_downloads=max_downloads,
                                       parent=self)
        self._icon_downloaders.add(downloader)
        downloader.signal_downloaded.connect(self._update_pkg_icon)
        downloader.finished.connect(self._finish_file_downloader)
        downloader.start()
        return downloader

    def set_download_icons(self, enabled):
        if self.download_icons == enabled:
            return
        self.download_icons = enabled
        if enabled:
            model = self._table_model
            self._download_package_icons(model.package_at(row) for row in range(model.rowCount()))
        else:
            self.stop_file_downloader()

    def _download_package_icons(self, packages):
        targets = [pkg for pkg in packages if self._should_download_icon(pkg)]
        if targets:
            downloader = self._start_file_downloader()
            for pkg in targets:
                downloader.get(pkg.model.icon_url, (pkg, pkg.model))

    def _finish_file_downloader(self):
        downloader = self.sender()
        self._icon_downloaders.discard(downloader)
        downloader.deleteLater()

    def stop_file_downloader(self, wait: bool = False) -> None:
        downloaders = tuple(self._icon_downloaders)
        for downloader in downloaders:
            downloader.stop()
        if wait:
            for downloader in downloaders:
                downloader.wait()
