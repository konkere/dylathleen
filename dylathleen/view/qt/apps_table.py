import os
from html import escape
from logging import Logger
from typing import Iterable, List, Optional

from PyQt5.QtCore import QEvent, QItemSelectionModel, Qt, QSize, QSignalBlocker, QTimer, pyqtSignal
from PyQt5.QtGui import QContextMenuEvent, QPixmap, QIcon, QCursor, QPainter, QPainterPath, QPalette, QPen
from PyQt5.QtWidgets import QAbstractItemView, QApplication, QTableView, QMenu, QToolButton, QWidget, \
    QHeaderView, QMessageBox, QLabel, QHBoxLayout, QSizePolicy

from dylathleen.api.abstract.cache import MemoryCache
from dylathleen.api.abstract.model import PackageStatus, CustomSoftwareAction
from dylathleen.api.abstract.view import MessageType
from dylathleen.commons.html import bold
from dylathleen.commons.regex import RE_URL
from dylathleen.view.qt.components import IconButton, QCustomMenuAction, QCustomToolbar
from dylathleen.view.qt.dialog import ConfirmationDialog
from dylathleen.view.qt.package_table_delegate import ElidedLabel, PackageTableDelegate, UpgradeToggleButton
from dylathleen.view.qt.package_table_model import PackageColumn, PackageTableModel, is_installed_runtime
from dylathleen.view.qt.package_type_list import package_type_icon
from dylathleen.view.qt.thread import URLFileDownloader
from dylathleen.view.qt.view_model import PackageKey, PackageView
from dylathleen.view.util import resource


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


class PackagesTable(QTableView):
    activePackageChanged = pyqtSignal()
    activePackageUpdated = pyqtSignal()
    MIN_FULL_WIDTH = 620
    DEFAULT_ICON_SIZE = QSize(16, 16)
    ICON_COLUMN_WIDTH = 24
    LAUNCH_COLUMN_WIDTH = 28
    FIXED_COLUMNS = {PackageColumn.ICON: ICON_COLUMN_WIDTH, PackageColumn.LAUNCH: LAUNCH_COLUMN_WIDTH}
    CONTROL_COLUMNS = (PackageColumn.INSTALLATION, PackageColumn.ACTIONS, PackageColumn.UPDATES)
    TEXT_COLUMNS = (PackageColumn.DESCRIPTION, PackageColumn.PUBLISHER, PackageColumn.VERSION, PackageColumn.NAME)
    TEXT_WIDTH_LIMITS = {PackageColumn.PUBLISHER: 0.12, PackageColumn.VERSION: 0.22, PackageColumn.NAME: 0.18}

    def __init__(self, parent: QWidget, icon_cache: MemoryCache, download_icons: bool, logger: Logger):
        super().__init__(parent)
        self.setObjectName('table_packages')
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
        self.setSelectionBehavior(QTableView.SelectRows)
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
        self.cache_type_icon = {}
        self.placeholder_icon = QIcon(resource.get_path('img/application-placeholder.svg'))
        self._launch_icon = QIcon(resource.get_path('img/lucide/play.svg'))
        self._column_hints = None
        self._column_timer = QTimer(self, singleShot=True)
        self._column_timer.timeout.connect(self._fit_columns)
        self._column_timer.start(0)

    def active_package(self) -> Optional[PackageView]:
        current = self.currentIndex()
        if current.isValid() and self.selectionModel().isSelected(current):
            return current.data(PackageTableModel.PackageRole)

    def _remember_active_package(self):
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
        return pkg.model.has_history() or \
            pkg.model.can_be_updated() or \
            pkg.model.can_be_downgraded() or \
            pkg.model.supports_ignored_updates() or \
            bool(pkg.model.get_custom_actions())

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
        if pkg is None or not self.has_any_settings(pkg):
            return False
        if position is None:
            self.scrollTo(index)
            position = self.viewport().mapToGlobal(self.visualRect(index).bottomLeft())
        self.show_pkg_actions(pkg, position)
        return True

    def show_pkg_actions(self, pkg: PackageView, position=None):
        menu_row = QMenu()
        menu_row.setSizePolicy(QSizePolicy.MinimumExpanding, QSizePolicy.Preferred)
        menu_row.setObjectName('app_actions')
        menu_row.setCursor(QCursor(Qt.PointingHandCursor))

        if pkg.model.installed:

            if pkg.model.can_be_updated() and not pkg.model.is_update_ignored():
                menu_row.addAction(QCustomMenuAction(parent=menu_row,
                                                     label=self.i18n['manage_window.apps_table.row.actions.upgrade'],
                                                     action=lambda: self.window.upgrade_package(pkg)))

            if pkg.model.has_history():
                def show_history():
                    self.window.begin_show_history(pkg)

                menu_row.addAction(QCustomMenuAction(parent=menu_row,
                                                     label=self.i18n["manage_window.apps_table.row.actions.history"],
                                                     action=show_history,
                                                     button_name='app_history'))

            if pkg.model.can_be_downgraded():

                def downgrade():
                    if not pkg.model.requires_downgrade_confirmation() or ConfirmationDialog(
                            title=self.i18n['manage_window.apps_table.row.actions.downgrade'],
                            body=self._parag(self.i18n['manage_window.apps_table.row.actions.downgrade.popup.body'].format(self._bold(str(pkg)))),
                            i18n=self.i18n).ask():
                        self.window.begin_downgrade(pkg)

                menu_row.addAction(QCustomMenuAction(parent=menu_row,
                                                     label=self.i18n["manage_window.apps_table.row.actions.downgrade"],
                                                     action=downgrade,
                                                     button_name='app_downgrade'))

            if pkg.model.supports_ignored_updates():
                if pkg.model.is_update_ignored():
                    action_label = self.i18n["manage_window.apps_table.row.actions.ignore_updates_reverse"]
                    button_name = 'revert_ignore_updates'
                else:
                    action_label = self.i18n["manage_window.apps_table.row.actions.ignore_updates"]
                    button_name = 'ignore_updates'

                def ignore_updates():
                    self.window.begin_ignore_updates(pkg)

                menu_row.addAction(QCustomMenuAction(parent=menu_row,
                                                     label=action_label,
                                                     button_name=button_name,
                                                     action=ignore_updates))

        custom_actions = pkg.model.get_custom_actions()
        if custom_actions:
            menu_row.addActions((self._map_custom_action(pkg, a, menu_row) for a in custom_actions))

        for action in menu_row.actions():
            action.triggered.connect(action.button.click)
        menu_row.adjustSize()
        menu_row.exec_(position if position is not None else QCursor.pos())

    def _map_custom_action(self, pkg: PackageView, action: CustomSoftwareAction, parent: QWidget) -> QCustomMenuAction:
        def custom_action():
            if action.i18n_confirm_key:
                body = self.i18n[action.i18n_confirm_key].format(bold(pkg.model.name))
            else:
                body = '{} ?'.format(self.i18n[action.i18n_label_key])

            if not action.requires_confirmation or ConfirmationDialog(icon=QIcon(pkg.model.get_type_icon_path()),
                                                                      title=self.i18n[action.i18n_label_key],
                                                                      body=self._parag(body),
                                                                      i18n=self.i18n).ask():
                self.window.begin_execute_custom_action(pkg, action)

        tip = self.i18n[action.i18n_description_key] if action.i18n_description_key else None
        return QCustomMenuAction(parent=parent,
                                 label=self.i18n[action.i18n_label_key],
                                 icon=QIcon(action.icon_path) if action.icon_path else None,
                                 tooltip=tip,
                                 action=custom_action)

    def update_package(self, pkg: PackageView):
        row = self._table_model.row_for(pkg)
        if row >= 0:
            previous = QApplication.focusWidget()
            column = next((col for col in PackageColumn if self._editor_contains(row, col, previous)), None)
            button_name = previous.objectName() if column is not None else ''
            self._update_row(row)
            self._invalidate_column_sizes()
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

    def _uninstall(self, pkg: PackageView):
        if ConfirmationDialog(title=self.i18n['manage_window.apps_table.row.actions.uninstall.popup.title'],
                              body=self._parag(
                                  self.i18n['manage_window.apps_table.row.actions.uninstall.popup.body'].format(
                                      self._bold(str(pkg)))),
                              i18n=self.i18n).ask():
            self.window.begin_uninstall(pkg)

    def _bold(self, text: str) -> str:
        return '<span style="font-weight: bold">{}</span>'.format(text)

    def _parag(self, text: str) -> str:
        return '<p>{}</p>'.format(text)

    def _install_app(self, pkgv: PackageView):

        body = self.i18n['manage_window.apps_table.row.actions.install.popup.body'].format(self._bold(str(pkgv)))

        confirm_icon = MessageType.INFO
        if not pkgv.model.is_trustable():
            warning = self.i18n["action.install.unverified.warning"]
            confirm_icon = MessageType.WARNING
            body += '<br/><br/> {}'.format(
                '<br/>'.join(('{}.'.format(phrase) for phrase in warning.split('.') if phrase)))

        if ConfirmationDialog(title=self.i18n['manage_window.apps_table.row.actions.install.popup.title'],
                              body=self._parag(body),
                              i18n=self.i18n,
                              confirmation_icon_type=confirm_icon).ask():
            self.window.install(pkgv)

    def _update_pkg_icon(self, url: str, content: Optional[bytes], target):
        pkg, model = target
        row = self._table_model.row_for(pkg)
        if not content or row < 0 or pkg.model is not model or model.icon_url != url:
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

    def update_packages(self, pkgs: List[PackageView], update_check_enabled: bool = True):
        # A page may hide the active package temporarily. Only user selection
        # and a change to the underlying list clear its saved key.
        with QSignalBlocker(self.selectionModel()):
            self._table_model.set_packages(pkgs, update_check_enabled)
            self.setEnabled(True)
            self.setColumnHidden(PackageColumn.UPDATES, not (pkgs and update_check_enabled))
            active_row = -1
            icon_targets = [pkg for pkg in pkgs if self._should_download_icon(pkg)] if self.download_icons else ()
            if icon_targets:
                downloader = self._start_file_downloader()
                for pkg in icon_targets:
                    downloader.get(pkg.model.icon_url, (pkg, pkg.model))

            for row, pkg in enumerate(pkgs):
                self._update_row(row)
                if active_row < 0 and pkg.key == self._active_key:
                    active_row = row

            self.scrollToTop()
            if active_row >= 0:
                column = PackageColumn.NAME if self.isColumnHidden(self._active_column) else self._active_column
                index = self._table_model.index(active_row, column)
                self.selectionModel().setCurrentIndex(index, QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows)
        self._invalidate_column_sizes()

    def uses_cell_widget(self, index):
        column = index.column()
        if column == PackageColumn.NAME:
            return False
        if column == PackageColumn.LAUNCH:
            pkg = index.data(PackageTableModel.PackageRole)
            return pkg is not None and pkg.model.installed and pkg.model.can_be_run()
        if column == PackageColumn.DESCRIPTION:
            pkg = index.data(PackageTableModel.PackageRole)
            return pkg is not None and is_installed_runtime(pkg)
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
            return self._runtime_widget(pkg, index.data(), index.data(Qt.ToolTipRole))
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

    def _gen_row_button(self, text: str, name: str, callback, tip: Optional[str] = None) -> QToolButton:
        col_bt = QToolButton()
        col_bt.setProperty('text_only', 'true')
        col_bt.setObjectName(name)
        col_bt.setCursor(QCursor(Qt.PointingHandCursor))
        col_bt.setText(text)
        col_bt.setFocusPolicy(Qt.StrongFocus)
        col_bt.clicked.connect(callback)

        if tip:
            col_bt.setToolTip(tip)

        return col_bt

    def _installation_widget(self, pkg: PackageView):
        toolbar = QCustomToolbar()
        toolbar.add_space()

        if pkg.model.installed:
            if pkg.model.can_be_uninstalled():
                def uninstall():
                    self._uninstall(pkg)

                item = self._gen_row_button(text=self.i18n['uninstall'].capitalize(),
                                            name='bt_uninstall',
                                            callback=uninstall,
                                            tip=self.i18n['manage_window.bt_uninstall.tip'])
            else:
                item = None

        elif pkg.model.can_be_installed():
            def install():
                self._install_app(pkg)

            item = self._gen_row_button(text=self.i18n['install'].capitalize(),
                                        name='bt_install',
                                        callback=install,
                                        tip=self.i18n['manage_window.bt_install.tip'])
        else:
            action = pkg.model.alternative_install_action()
            item = self._gen_row_button(text=self.i18n[action.i18n_label_key], name='bt_install_source',
                                        callback=lambda: self.window.begin_execute_custom_action(pkg, action),
                                        tip=self.i18n[action.i18n_description_key]) if action else None

        toolbar.add_widget(item)
        toolbar.add_space()
        return toolbar

    def _type_widget(self, pkg: PackageView, index):
        package_type = pkg.model.get_type()
        icon = self.cache_type_icon.get(package_type)
        if icon is None:
            icon = package_type_icon(package_type, pkg.model.get_type_icon_path())
            self.cache_type_icon[package_type] = icon

        col_type_icon = QLabel()
        col_type_icon.setProperty('icon', 'true')
        col_type_icon.setSizePolicy(QSizePolicy.MinimumExpanding, QSizePolicy.Preferred)
        col_type_icon.setPixmap(icon.pixmap(self.window.windowHandle(), self.DEFAULT_ICON_SIZE))
        col_type_icon.setAccessibleName(index.data(Qt.AccessibleTextRole))
        col_type_icon.setToolTip(index.data(Qt.ToolTipRole))
        return col_type_icon

    def _version_widget(self, pkg: PackageView):
        label_version = ElidedLabel(str(pkg.model.version if pkg.model.version else '?'))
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

        if pkg.model.version:
            tooltip = self.i18n['version.installed'] if pkg.model.installed else self.i18n['version']
        else:
            tooltip = self.i18n['version.unknown']

        if pkg.model.installed and pkg.model.update and not pkg.model.is_update_ignored():
            label_version.setProperty('update', 'true')
            tooltip = pkg.model.get_update_tip() or self.i18n['version.installed_outdated']

        if pkg.model.installed and pkg.model.is_update_ignored():
            label_version.setProperty('ignored', 'true')
            tooltip = self.i18n['version.updates_ignored']

        if pkg.model.installed and pkg.model.update and not pkg.model.is_update_ignored() and pkg.model.version and pkg.model.latest_version and pkg.model.version != pkg.model.latest_version:
            tooltip = f"{tooltip} ({self.i18n['version.installed']}: {pkg.model.version}  |  " \
                      f"{self.i18n['version.latest']}: {pkg.model.latest_version})"
            label_version.setText(f"{label_version.text()} > {pkg.model.latest_version}")

        if pkg.model.update and not pkg.model.is_update_ignored():
            preview = pkg.model.update_version_label(self.i18n)
            if preview:
                label_version.setText(preview)
                tooltip = preview

        check_message = pkg.model.get_update_check_message()
        if check_message:
            tooltip = f'{tooltip}\n{check_message}'
            status = pkg.model.get_update_check_label()
            if status and not pkg.model.version:
                label_version.setText(status)
            else:
                label_version.setText(f'{label_version.text()}\n{status or check_message}')

        if is_installed_runtime(pkg):
            model = pkg.model
            if model.branch:
                branch = self.i18n['flatpak.runtime.branch'].format(model.branch)
                version = label_version.text()
                if version == '?':
                    label_version.setText(branch)
                elif version != model.branch:
                    label_version.setText(f'{version} · {branch}')
            if model.ref:
                tooltip = f'{tooltip}\n{model.ref}'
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

    def _runtime_widget(self, pkg, description, tooltip):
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
        if model.runtime_apps is None:
            toolbar.add_widget(self._runtime_status('flatpak.runtime.unknown'))
        else:
            label = self.i18n['flatpak.runtime.apps'].format(len(model.runtime_apps))
            details = [f'{model.ref} ({model.installation})']
            if model.extension_parents:
                details.extend([self.i18n['flatpak.runtime.parents'], *model.extension_parents])
            button = self._gen_row_button(label, 'flatpak_runtime_apps',
                                          lambda: self._show_runtime_apps(model), '\n'.join(details))
            button.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
            toolbar.add_widget(button)
        # Keep the runtime controls' height when the editor inherits the table style.
        toolbar.setMinimumHeight(toolbar.sizeHint().height())
        return toolbar

    def _show_runtime_apps(self, model):
        lines = [f'{model.ref} ({model.installation})']
        if model.extension_parents:
            lines.extend([self.i18n['flatpak.runtime.parents'], *model.extension_parents])
        if model.runtime_apps:
            lines.append(self.i18n['flatpak.runtime.apps'].format(len(model.runtime_apps)))
            lines.extend(f'{name} — {ref} ({scope})' for name, ref, scope in model.runtime_apps)
        else:
            lines.append(self.i18n['flatpak.runtime.none'])
        QMessageBox.information(self, self.i18n['flatpak.runtime.title'], '<br>'.join(map(escape, lines)))

    def _publisher_widget(self, pkg: PackageView):
        item = QCustomToolbar(spacing=4, alignment=Qt.AlignVCenter)
        item.layout().setContentsMargins(2, 0, 2, 0)
        publisher = (pkg.model.get_publisher() or '').strip()
        lb_name = ElidedLabel(publisher or self.i18n['unknown'])
        lb_name.setObjectName('app_publisher')
        lb_name.setTextFormat(Qt.PlainText)
        if not publisher and not pkg.model.installed:
            lb_name.setProperty('publisher_known', 'false')
        item.layout().addWidget(lb_name, 1)

        if publisher:
            lb_name.setToolTip(f"{self.i18n['publisher'].capitalize()}: {escape(publisher)}")
            if pkg.model.is_trustable():
                lb_verified = QLabel()
                lb_verified.setObjectName('icon_publisher_verified')
                lb_verified.setCursor(QCursor(Qt.WhatsThisCursor))
                lb_verified.setToolTip(self.i18n['publisher.verified'].capitalize())
                item.add_widget(lb_verified)

        return item

    def _launch_widget(self, pkg: PackageView):
        button = QToolButton()
        button.setObjectName('app_run')
        button.setIcon(self._launch_icon)
        button.setIconSize(self.DEFAULT_ICON_SIZE)
        button.setFixedSize(24, 24)
        button.setCursor(Qt.PointingHandCursor)
        button.setFocusPolicy(Qt.StrongFocus)
        button.setToolTip(self.i18n['action.run.tooltip'])
        button.setAccessibleName(f"{self.i18n['table.packages.launch']} — {pkg.name}")
        button.clicked.connect(lambda: self.window.begin_launch_package(pkg))

        toolbar = QCustomToolbar(alignment=Qt.AlignCenter)
        toolbar.add_widget(button)
        return toolbar

    def _actions_widget(self, pkg: PackageView):
        toolbar = QCustomToolbar()
        toolbar.setObjectName('app_actions')
        toolbar.add_space()

        settings = self.has_any_settings(pkg)

        if pkg.model.installed:
            def handle_custom_actions():
                self.show_pkg_actions(pkg)

            bt = IconButton(i18n=self.i18n, action=handle_custom_actions, tooltip=self.i18n['action.settings.tooltip'])
            bt.setObjectName('app_actions')
            bt.setAccessibleName(self.i18n['action.settings.tooltip'])
            bt.setFocusPolicy(Qt.StrongFocus)
            bt.setEnabled(bool(settings))
            toolbar.layout().addWidget(bt)

        if not pkg.model.installed:
            def show_screenshots():
                self.window.begin_show_screenshots(pkg)

            bt = IconButton(i18n=self.i18n, action=show_screenshots,
                            tooltip=self.i18n['action.screenshots.tooltip'])
            bt.setObjectName('app_screenshots')
            bt.setAccessibleName(self.i18n['action.screenshots.tooltip'])
            bt.setFocusPolicy(Qt.StrongFocus)

            if not pkg.model.has_screenshots():
                bt.setEnabled(False)
                bt.setProperty('_enabled', 'false')

            toolbar.layout().addWidget(bt)

        def show_info():
            self.window.begin_show_info(pkg)

        bt = IconButton(i18n=self.i18n, action=show_info, tooltip=self.i18n['action.info.tooltip'])
        bt.setObjectName('app_info')
        bt.setAccessibleName(self.i18n['action.info.tooltip'])
        bt.setFocusPolicy(Qt.StrongFocus)
        bt.setEnabled(bool(pkg.model.has_info()))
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
            self._invalidate_column_sizes()

    def _invalidate_column_sizes(self):
        self._column_hints = None
        self._column_timer.start(0)

    def _fit_row_heights(self):
        default_height = self.verticalHeader().defaultSectionSize()
        for row in range(self._table_model.rowCount()):
            height = default_height
            columns = self.CONTROL_COLUMNS
            if is_installed_runtime(self._table_model.package_at(row)):
                columns += (PackageColumn.VERSION, PackageColumn.DESCRIPTION)
            for column in columns:
                editor = self.indexWidget(self._table_model.index(row, column))
                if editor is not None:
                    height = max(height, editor.minimumHeight(), editor.sizeHint().height())
            if self.rowHeight(row) != height:
                self.setRowHeight(row, height)

    def _measure_columns(self, columns):
        header = self.horizontalHeader()
        minimums, preferred = {}, {}
        for column in columns:
            if column in self.FIXED_COLUMNS:
                preferred[column] = minimums[column] = self.FIXED_COLUMNS[column]
                continue
            heading = max(header.minimumSectionSize(), header.sectionSizeHint(column))
            editors = (editor for row in range(self._table_model.rowCount())
                       if (editor := self.indexWidget(self._table_model.index(row, column))) is not None)
            if column in self.TEXT_COLUMNS:
                # Text headings can elide in a narrow viewport while embedded runtime controls keep their space.
                editor_width = max((editor.minimumSizeHint().width() for editor in editors), default=0)
                minimums[column] = max(header.minimumSectionSize(), editor_width)
                preferred[column] = max(heading, self.sizeHintForColumn(column))
            else:
                # Qt's content measurements may sample rows on very large pages.
                width = max((editor.sizeHint().width() for editor in editors), default=0)
                preferred[column] = minimums[column] = max(heading, width)
        return minimums, preferred

    def _fit_columns(self):
        columns = tuple(column for column in PackageColumn if not self.isColumnHidden(column))
        if self._column_hints is None or columns != self._column_hints[0]:
            self._fit_row_heights()
            self._column_hints = columns, *self._measure_columns(columns)
        _, minimums, preferred = self._column_hints
        available = self.viewport().width()
        if available <= 0:
            return
        widths = {column: max(minimums[column], min(preferred[column],
                                                  int(available * self.TEXT_WIDTH_LIMITS.get(column, 1))))
                  for column in columns}

        overflow = sum(widths.values()) - available
        for column in self.TEXT_COLUMNS:
            if overflow <= 0:
                break
            if column in widths:
                reduction = min(overflow, widths[column] - minimums[column])
                widths[column] -= reduction
                overflow -= reduction
        if overflow < 0 and PackageColumn.DESCRIPTION in widths:
            widths[PackageColumn.DESCRIPTION] -= overflow

        header = self.horizontalHeader()
        for column, width in widths.items():
            if header.sectionSize(column) != width:
                header.resizeSection(column, width)

    def _start_file_downloader(self, max_workers: int = 50, max_downloads: int = -1) -> URLFileDownloader:
        downloader = URLFileDownloader(logger=self.logger, max_workers=max_workers, max_downloads=max_downloads,
                                       parent=self)
        self._icon_downloaders.add(downloader)
        downloader.signal_downloaded.connect(self._update_pkg_icon)
        downloader.finished.connect(self._finish_file_downloader)
        downloader.start()
        return downloader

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
