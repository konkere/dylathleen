import operator
import os
from functools import reduce
from html import escape
from logging import Logger
from threading import Lock
from typing import Dict, Iterable, List, Optional

from PyQt5.QtCore import Qt, QSize, QSignalBlocker
from PyQt5.QtGui import QPixmap, QIcon, QCursor, QPainter, QPainterPath, QPalette, QPen
from PyQt5.QtWidgets import QTableWidget, QTableView, QMenu, QToolButton, QWidget, \
    QHeaderView, QMessageBox, QLabel, QHBoxLayout, QToolBar, QSizePolicy

from dylathleen.api.abstract.cache import MemoryCache
from dylathleen.api.abstract.model import PackageStatus, CustomSoftwareAction
from dylathleen.api.abstract.view import MessageType
from dylathleen.commons.html import strip_html, bold
from dylathleen.commons.regex import RE_URL
from dylathleen.view.qt.components import IconButton, QCustomMenuAction, QCustomToolbar
from dylathleen.view.qt.dialog import ConfirmationDialog
from dylathleen.view.qt.qt_utils import get_current_screen_geometry
from dylathleen.view.qt.thread import URLFileDownloader
from dylathleen.view.qt.view_model import PackageKey, PackageView
from dylathleen.view.util.translation import I18n


class RuntimePinButton(QToolButton):
    def __init__(self, pinned, action_label, tooltip, callback):
        super().__init__()
        self.pinned = pinned
        self.setObjectName('flatpak_pin')
        self.setAccessibleName(action_label)
        self.setToolTip(tooltip)
        self.setCursor(Qt.PointingHandCursor)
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


class UpgradeToggleButton(QToolButton):

    def __init__(self, pkg: Optional[PackageView], root: QWidget, i18n: I18n, checked: bool = True,
                 clickable: bool = True):
        super(UpgradeToggleButton, self).__init__()
        self.app_view = pkg
        self.root = root

        self.setCursor(QCursor(Qt.PointingHandCursor))
        self.setCheckable(True)

        if clickable:
            self.clicked.connect(self.change_state)

        if not clickable and not checked:
            self.setProperty('enabled', 'false')

        if not checked:
            self.setChecked(True)
            if clickable:
                self.setProperty('toggled', 'false')

        if clickable:
            self.setToolTip('{} {}'.format(i18n['manage_window.apps_table.upgrade_toggle.tooltip'],
                                           i18n['manage_window.apps_table.upgrade_toggle.enabled.tooltip']))
        else:
            if not checked:
                self.setEnabled(False)

                tooltip = i18n['{}.update.disabled.tooltip'.format(pkg.model.gem_name)]

                if tooltip:
                    self.setToolTip(tooltip)
                else:
                    self.setToolTip('{} {}'.format(i18n['manage_window.apps_table.upgrade_toggle.tooltip'],
                                                   i18n['manage_window.apps_table.upgrade_toggle.disabled.tooltip']))
            else:
                self.setCheckable(False)

    def change_state(self, not_checked: bool):
        self.app_view.update_checked = not not_checked
        self.setProperty('toggled', str(self.app_view.update_checked).lower())
        self.root.update_bt_upgrade()
        self.style().unpolish(self)
        self.style().polish(self)


class PackagesTable(QTableWidget):
    COL_NUMBER = 9
    ACTIONS_COLUMN = 7
    DEFAULT_ICON_SIZE = QSize(16, 16)

    def __init__(self, parent: QWidget, icon_cache: MemoryCache, download_icons: bool, logger: Logger):
        super(PackagesTable, self).__init__()
        self.setObjectName('table_packages')
        self.setParent(parent)
        self.window = parent
        self.i18n = self.window.i18n
        self.download_icons = download_icons
        self.logger = logger
        self.setColumnCount(self.COL_NUMBER)
        self.setFocusPolicy(Qt.NoFocus)
        self.setShowGrid(False)
        self.verticalHeader().setVisible(False)
        self.horizontalHeader().setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.horizontalHeader().setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Preferred)
        self.setSelectionBehavior(QTableView.SelectRows)
        self._active_key: Optional[PackageKey] = None
        self._active_column = 1
        self.currentCellChanged.connect(self._remember_active_package)
        self.itemSelectionChanged.connect(self._remember_active_package)
        headers = ('name', 'version', 'description', 'publisher', 'type',
                   'table.packages.installation', 'table.packages.actions', 'updates')
        self.setHorizontalHeaderLabels(['', *(self.i18n[key].capitalize() for key in headers)])
        self.hideColumn(self.COL_NUMBER - 1)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Preferred)
        self.horizontalScrollBar().setCursor(QCursor(Qt.PointingHandCursor))
        self.verticalScrollBar().setCursor(QCursor(Qt.PointingHandCursor))

        self.file_downloader: Optional[URLFileDownloader] = None

        self.icon_cache = icon_cache
        self.lock_async_data = Lock()
        self.setRowHeight(80, 80)
        self.cache_type_icon = {}
        self.cache_default_icon: Dict[str, QIcon] = dict()

    def _remember_active_package(self):
        current = self.currentIndex()
        if current.isValid() and self.selectionModel().isSelected(current):
            toolbar = self.cellWidget(current.row(), self.ACTIONS_COLUMN)
            if toolbar is not None:
                self._active_key = toolbar.package_view.key
                self._active_column = current.column()
                return

        self._active_key = None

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
        row = self.rowAt(event.pos().y())
        toolbar = self.cellWidget(row, self.ACTIONS_COLUMN) if row >= 0 else None
        if toolbar and self.has_any_settings(toolbar.package_view):
            self.show_pkg_actions(toolbar.package_view, event.globalPos())
            event.accept()
        else:
            super().contextMenuEvent(event)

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

    def refresh(self, pkg: PackageView):
        screen_width = get_current_screen_geometry(self.parent()).width()
        self._update_row(pkg, screen_width, update_check_enabled=False, change_update_col=False)

    def update_package(self, pkg: PackageView, screen_width: int, change_update_col: bool = False):
        if self.download_icons and pkg.model.icon_url and pkg.model.icon_url.startswith("http"):
            self._setup_file_downloader(max_workers=1, max_downloads=1)
            self.file_downloader.get(pkg.model.icon_url, pkg.table_index)

        self._update_row(pkg, screen_width, change_update_col=change_update_col)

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

    def _update_pkg_icon(self, url_: str,  content: Optional[bytes], table_idx: int):
        if not content:
            return content

        icon_data = self.icon_cache.get(url_)
        icon_was_cached = True

        if not icon_data:
            icon_bytes = content

            if not icon_bytes:
                return

            icon_was_cached = False
            pixmap = QPixmap()
            pixmap.loadFromData(icon_bytes)

            if not pixmap.isNull():
                icon = QIcon(pixmap)
                icon_data = {'icon': icon, 'bytes': icon_bytes}
                self.icon_cache.add(url_, icon_data)

        if icon_data:
            for pkg in self.window.pkgs:
                if pkg.table_index == table_idx and pkg.model.icon_url == url_:
                    self._update_icon(self.cellWidget(table_idx, 0), icon_data['icon'])

                    if pkg.model.supports_disk_cache() and pkg.model.get_disk_icon_path() and icon_data['bytes']:
                        if not icon_was_cached or not os.path.exists(pkg.model.get_disk_icon_path()):
                            self.window.manager.cache_to_disk(pkg=pkg.model, icon_bytes=icon_data['bytes'],
                                                              only_icon=True)

    def update_packages(self, pkgs: List[PackageView], update_check_enabled: bool = True):
        # Rebuilding cells also clears Qt's selection. Preserve the active key until
        # a user changes the selection or the package leaves the underlying list.
        with QSignalBlocker(self):
            self.setRowCount(0)
            self.setEnabled(True)
            self.setColumnHidden(self.COL_NUMBER - 1, not (pkgs and update_check_enabled))

            if not pkgs:
                return

            screen_width = get_current_screen_geometry(self.parent()).width()
            self.setRowCount(len(pkgs))
            file_downloader_defined = False
            active_row = -1

            for idx, pkg in enumerate(pkgs):
                pkg.table_index = idx
                if active_row < 0 and pkg.key == self._active_key:
                    active_row = idx

                if self.download_icons and pkg.model.status == PackageStatus.READY and pkg.model.icon_url \
                        and RE_URL.match(pkg.model.icon_url):
                    if not file_downloader_defined:
                        self._setup_file_downloader()
                        file_downloader_defined = True

                    self.file_downloader.get(pkg.model.icon_url, idx)

                self._update_row(pkg, screen_width, update_check_enabled)

            self.scrollToTop()
            if active_row >= 0:
                column = 1 if self.isColumnHidden(self._active_column) else self._active_column
                self.setCurrentCell(active_row, column)

    def _update_row(self, pkg: PackageView, screen_width: int,
                    update_check_enabled: bool = True, change_update_col: bool = True):
        self._set_col_icon(0, pkg)
        self._set_col_name(1, pkg, screen_width)
        self._set_col_version(2, pkg, screen_width)
        self._set_col_description(3, pkg, screen_width)
        self._set_col_publisher(4, pkg, screen_width)
        self._set_col_type(5, pkg)
        self._set_col_installed(6, pkg)
        self._set_col_actions(self.ACTIONS_COLUMN, pkg)

        if change_update_col and update_check_enabled:
            if pkg.model.installed and not pkg.model.is_update_ignored() and pkg.model.update:
                col_update = QCustomToolbar()
                col_update.add_space()
                col_update.add_widget(UpgradeToggleButton(pkg=pkg,
                                                          root=self.window,
                                                          i18n=self.i18n,
                                                          checked=pkg.update_checked if pkg.model.can_be_updated() else False,
                                                          clickable=pkg.model.can_be_updated()))
                col_update.add_space()
            else:
                col_update = QLabel()

            self.setCellWidget(pkg.table_index, 8, col_update)

    def _gen_row_button(self, text: str, name: str, callback, tip: Optional[str] = None) -> QToolButton:
        col_bt = QToolButton()
        col_bt.setProperty('text_only', 'true')
        col_bt.setObjectName(name)
        col_bt.setCursor(QCursor(Qt.PointingHandCursor))
        col_bt.setText(text)
        col_bt.clicked.connect(callback)

        if tip:
            col_bt.setToolTip(tip)

        return col_bt

    def _set_col_installed(self, col: int, pkg: PackageView):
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
        self.setCellWidget(pkg.table_index, col, toolbar)

    def _set_col_type(self, col: int, pkg: PackageView):
        icon_data = self.cache_type_icon.get(pkg.model.get_type())

        if icon_data is None:
            icon = QIcon(pkg.model.get_type_icon_path())
            pixmap = icon.pixmap(self._get_icon_size(icon))
            icon_data = {'px': pixmap, 'tip': '{}: {}'.format(self.i18n['type'], pkg.get_type_label())}
            self.cache_type_icon[pkg.model.get_type()] = icon_data

        col_type_icon = QLabel()
        col_type_icon.setProperty('icon', 'true')
        col_type_icon.setSizePolicy(QSizePolicy.MinimumExpanding, QSizePolicy.Preferred)
        col_type_icon.setPixmap(icon_data['px'])
        col_type_icon.setToolTip(icon_data['tip'])
        self.setCellWidget(pkg.table_index, col, col_type_icon)

    def _set_col_version(self, col: int, pkg: PackageView, screen_width: int):
        label_version = QLabel(str(pkg.model.version if pkg.model.version else '?'))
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

            if label_version.sizeHint().width() / screen_width > 0.22:
                label_version.setText(pkg.model.latest_version)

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

        if getattr(pkg.model, 'runtime', False) and pkg.model.installed and pkg.model.get_type() == 'flatpak':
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
                item.layout().addWidget(QLabel(self.i18n['flatpak.pin.unknown']))

        item.setToolTip(tooltip)
        self.setCellWidget(pkg.table_index, col, item)

    def _read_default_icon(self, pkgv: PackageView):
        icon_path = pkgv.model.get_default_icon_path()
        icon = self.cache_default_icon.get(icon_path)

        if not icon:
            icon = QIcon(icon_path)
            self.cache_default_icon[icon_path] = icon

        return icon

    def _set_col_icon(self, col: int, pkg: PackageView):
        icon_path = pkg.model.get_disk_icon_path()
        if pkg.model.installed and pkg.model.supports_disk_cache() and icon_path:
            if icon_path.startswith('/'):
                if os.path.isfile(icon_path):
                    with open(icon_path, 'rb') as f:
                        icon_bytes = f.read()
                        pixmap = QPixmap()
                        pixmap.loadFromData(icon_bytes)
                        icon = QIcon(pixmap)
                        self.icon_cache.add_non_existing(pkg.model.icon_url, {'icon': icon, 'bytes': icon_bytes})
                else:
                    icon = self._read_default_icon(pkg)
            else:
                try:
                    icon = QIcon.fromTheme(icon_path)

                    if icon.isNull():
                        icon = self._read_default_icon(pkg)
                    elif pkg.model.icon_url:
                        self.icon_cache.add_non_existing(pkg.model.icon_url, {'icon': icon, 'bytes': None})

                except Exception:
                    icon = self._read_default_icon(pkg)

        elif not pkg.model.icon_url:
            icon = self._read_default_icon(pkg)
        else:
            icon_data = self.icon_cache.get(pkg.model.icon_url)
            icon = icon_data['icon'] if icon_data else self._read_default_icon(pkg)

        col_icon = QLabel()
        col_icon.setProperty('icon', 'true')
        col_icon.setSizePolicy(QSizePolicy.MinimumExpanding, QSizePolicy.Preferred)
        self._update_icon(col_icon, icon)
        self.setCellWidget(pkg.table_index, col, col_icon)

    def _set_col_name(self, col: int, pkg: PackageView, screen_width: int):
        col_name = QLabel()
        col_name.setObjectName('app_name')
        col_name.setSizePolicy(QSizePolicy.MinimumExpanding, QSizePolicy.Preferred)

        name = pkg.model.get_display_name().strip()
        if name:
            col_name.setToolTip('{}: {}'.format(self.i18n['app.name'].lower(), pkg.model.get_name_tooltip()))
        else:
            name = '...'
            col_name.setToolTip(self.i18n['app.name'].lower())

        col_name.setText(name)
        screen_perc = col_name.sizeHint().width() / screen_width

        if screen_perc > 0.15:
            max_chars = int(len(name) * 0.15 / screen_perc) - 3
            col_name.setText(name[0:max_chars] + '...')

        self.setCellWidget(pkg.table_index, col, col_name)

    def _update_icon(self, label: QLabel, icon: QIcon):
        label.setPixmap(icon.pixmap(self._get_icon_size(icon)))

    def _get_icon_size(self, icon: QIcon) -> QSize:
        sizes = icon.availableSizes()
        return sizes[-1] if sizes else self.DEFAULT_ICON_SIZE

    def _set_col_description(self, col: int, pkg: PackageView, screen_width: int):
        item = QLabel()
        item.setObjectName('app_description')
        item.setTextFormat(Qt.PlainText)

        if pkg.model.description is not None or not pkg.model.is_application() or pkg.model.status == PackageStatus.READY:
            desc = pkg.model.description.split('\n')[0] if pkg.model.description else pkg.model.description
        else:
            desc = '...'

        if desc and desc != '...':
            desc = strip_html(desc)

        item.setText(desc)

        current_width_perc = item.sizeHint().width() / screen_width
        if current_width_perc > 0.18:
            max_width = int(len(desc) * 0.18 / current_width_perc) - 3
            desc = desc[0:max_width] + '...'
            item.setText(desc)

        if pkg.model.description:
            item.setToolTip('<p>' + escape(pkg.model.description).replace('\n', '<br>') + '</p>')

        if getattr(pkg.model, 'runtime', False) and pkg.model.installed and pkg.model.get_type() == 'flatpak':
            model = pkg.model
            toolbar = QCustomToolbar(spacing=8, alignment=Qt.AlignVCenter)
            item.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
            item.setMinimumWidth(0)
            item.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
            toolbar.layout().addWidget(item, 1)
            if model.runtime_apps is None:
                toolbar.add_widget(QLabel(self.i18n['flatpak.runtime.unknown']))
            else:
                label = self.i18n['flatpak.runtime.apps'].format(len(model.runtime_apps))
                details = [f'{model.ref} ({model.installation})']
                if model.extension_parents:
                    details.extend([self.i18n['flatpak.runtime.parents'], *model.extension_parents])
                button = self._gen_row_button(label, 'flatpak_runtime_apps',
                                              lambda: self._show_runtime_apps(model), '\n'.join(details))
                button.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
                toolbar.add_widget(button)
            item = toolbar
            version_cell = self.cellWidget(pkg.table_index, 2)
            if version_cell:
                height = max(version_cell.sizeHint().height(), toolbar.sizeHint().height())
                self.setRowHeight(pkg.table_index, max(self.verticalHeader().defaultSectionSize(), height))

        self.setCellWidget(pkg.table_index, col, item)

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

    def _set_col_publisher(self, col: int, pkg: PackageView, screen_width: int):
        item = QToolBar()

        publisher = pkg.model.get_publisher()
        full_publisher = None

        lb_name = QLabel()
        lb_name.setObjectName('app_publisher')

        if publisher:
            publisher = publisher.strip()
            full_publisher = publisher

            if publisher:
                lb_name.setText(publisher)
                screen_perc = lb_name.sizeHint().width() / screen_width

                if screen_perc > 0.12:
                    max_chars = int(len(publisher) * 0.12 / screen_perc) - 3
                    publisher = publisher[0: max_chars] + '...'
                    lb_name.setText(publisher)

        if not publisher:
            if not pkg.model.installed:
                lb_name.setProperty('publisher_known', 'false')

            publisher = self.i18n['unknown']

        lb_name.setText(f'  {publisher}')
        item.addWidget(lb_name)

        if publisher and full_publisher:
            lb_name.setToolTip(
                self.i18n['publisher'].capitalize() + ((': ' + full_publisher) if full_publisher else ''))

            if pkg.model.is_trustable():
                lb_verified = QLabel()
                lb_verified.setObjectName('icon_publisher_verified')
                lb_verified.setCursor(QCursor(Qt.WhatsThisCursor))
                lb_verified.setToolTip(self.i18n['publisher.verified'].capitalize())
                item.addWidget(lb_verified)
            else:
                lb_name.setText(lb_name.text() + "   ")

        self.setCellWidget(pkg.table_index, col, item)

    def _set_col_actions(self, col: int, pkg: PackageView):
        toolbar = QCustomToolbar()
        toolbar.package_view = pkg
        toolbar.setObjectName('app_actions')
        toolbar.add_space()

        if pkg.model.installed:
            def run():
                self.window.begin_launch_package(pkg)

            bt = IconButton(i18n=self.i18n, action=run, tooltip=self.i18n['action.run.tooltip'])
            bt.setObjectName('app_run')

            if not pkg.model.can_be_run():
                bt.setEnabled(False)
                bt.setProperty('_enabled', 'false')
                reason = pkg.model.get_launch_disabled_reason()
                if reason:
                    bt.setToolTip(self.i18n[reason])

            toolbar.layout().addWidget(bt)

        settings = self.has_any_settings(pkg)

        if pkg.model.installed:
            def handle_custom_actions():
                self.show_pkg_actions(pkg)

            bt = IconButton(i18n=self.i18n, action=handle_custom_actions, tooltip=self.i18n['action.settings.tooltip'])
            bt.setObjectName('app_actions')
            bt.setEnabled(bool(settings))
            toolbar.layout().addWidget(bt)

        if not pkg.model.installed:
            def show_screenshots():
                self.window.begin_show_screenshots(pkg)

            bt = IconButton(i18n=self.i18n, action=show_screenshots,
                            tooltip=self.i18n['action.screenshots.tooltip'])
            bt.setObjectName('app_screenshots')

            if not pkg.model.has_screenshots():
                bt.setEnabled(False)
                bt.setProperty('_enabled', 'false')

            toolbar.layout().addWidget(bt)

        def show_info():
            self.window.begin_show_info(pkg)

        bt = IconButton(i18n=self.i18n, action=show_info, tooltip=self.i18n['action.info.tooltip'])
        bt.setObjectName('app_info')
        bt.setEnabled(bool(pkg.model.has_info()))
        toolbar.layout().addWidget(bt)

        self.setCellWidget(pkg.table_index, col, toolbar)

    def change_headers_policy(self, policy: QHeaderView = QHeaderView.ResizeToContents, maximized: bool = False):
        header_horizontal = self.horizontalHeader()
        for i in range(self.columnCount()):
            if maximized:
                if i == 3:
                    header_horizontal.setSectionResizeMode(i, QHeaderView.Stretch)
                else:
                    header_horizontal.setSectionResizeMode(i, QHeaderView.ResizeToContents)
            else:
                header_horizontal.setSectionResizeMode(i, policy)

    def get_width(self):
        return reduce(operator.add, [self.columnWidth(i) for i in range(self.columnCount())])

    def _setup_file_downloader(self, max_workers: int = 50, max_downloads: int = -1) -> None:
        self.file_downloader = URLFileDownloader(logger=self.logger,
                                                 max_workers=max_workers,
                                                 max_downloads=max_downloads,
                                                 parent=self)
        self.file_downloader.signal_downloaded.connect(self._update_pkg_icon)
        self.file_downloader.start()

    def stop_file_downloader(self, wait: bool = False) -> None:
        if self.file_downloader:
            self.file_downloader.stop()

            if wait:
                self.file_downloader.wait()
