import logging
import os.path
import shutil
import time
from html import escape
from itertools import chain
from pathlib import Path
from typing import List, Type, Set, Tuple, Optional

from PyQt5.QtCore import Qt, pyqtSignal, QEvent, QRect, QSize, QTimer
from PyQt5.QtGui import QIcon, QPainter, QCursor, QCloseEvent, QShowEvent
from PyQt5.QtWidgets import QWidget, QVBoxLayout, QCheckBox, QAction, QActionGroup, \
    QLabel, QGridLayout, QPushButton, QApplication, QSizePolicy, \
    QMenu, QHBoxLayout, QSpacerItem, QToolButton, QStackedLayout, QStyle, QStyleOptionButton

from dylathleen.api import user
from dylathleen.api.abstract.cache import MemoryCache
from dylathleen.api.abstract.context import ApplicationContext
from dylathleen.api.abstract.controller import SoftwareManager, SoftwareAction, InventoryState
from dylathleen.api.abstract.model import SoftwarePackage
from dylathleen.api.abstract.view import MessageType
from dylathleen.api.http import HttpClient
from dylathleen.commons.html import bold, description_text
from dylathleen.commons.icon_choices import icon_key
from dylathleen.view.core.config import CoreConfigManager
from dylathleen.view.core.profile import get_profile
from dylathleen.view.core.tray_client import notify_tray
from dylathleen.view.qt import dialog, qt_utils
from dylathleen.view.qt.about import AboutPage
from dylathleen.view.qt.apps_table import PackagesTable
from dylathleen.view.qt.components import QtComponentsManager, to_widget, QSearchBar, QCustomToolbar
from dylathleen.view.qt.dialog import ConfirmationDialog
from dylathleen.view.qt.upgrade_preview import UpgradeConfirmation, UpgradePreviewQt
from dylathleen.view.qt.flow_layout import FlowLayout
from dylathleen.view.qt.history import HistoryDialog
from dylathleen.view.qt.info import InfoDialog
from dylathleen.view.qt.inspector import BACKENDS, PackageInspector, NAMES
from dylathleen.view.qt.inventory_snapshot import SnapshotTable, load_inventory, save_inventory
from dylathleen.view.qt.package_actions import package_cancel_label
from dylathleen.view.qt.package_list import (ALL_PACKAGE_TYPES, PackageFilters, PackageSelection, apply_installed_changes,
                                             apply_search_changes, merge_installed_packages, paginate_packages,
                                             select_packages, summarize_packages)
from dylathleen.view.qt.package_sort import FIELDS, PackageSort, ordered_packages
from dylathleen.view.qt.package_table_model import PackageColumn
from dylathleen.view.qt.package_table_delegate import ElidedLabel
from dylathleen.view.qt.package_type_list import PackageTypeList
from dylathleen.view.qt.progress import LogDivider, OperationLog, OperationProgressPanel
from dylathleen.view.qt.root import RootDialog
from dylathleen.view.qt.screenshots import ScreenshotsDialog
from dylathleen.view.qt.settings import SettingsPage
from dylathleen.view.qt.icon_picker import IconPickerPage
from dylathleen.view.qt.backend_actions import BackendActionsPage
from dylathleen.view.qt.thread import UpgradeSelected, RefreshApps, UninstallPackage, DowngradePackage, ShowPackageInfo, \
    ShowPackageHistory, SearchPackages, InstallPackage, NotifyPackagesReady, \
    ListWarnings, \
    AsyncAction, LaunchPackage, ApplyFilters, CustomSoftwareAction, ShowScreenshots, CustomAction, \
    NotifyInstalledLoaded, \
    IgnorePackageUpdates, UninstallSelected
from dylathleen.view.qt.table_state import load_table_state, restored_position, save_table_state
from dylathleen.view.qt.view_model import PackageKey, PackageView, PackageViewStatus
from dylathleen.view.qt.workspace_icons import glyph_icon
from dylathleen.view.qt.workspace_style import apply_workspace_style
from dylathleen.view.util import util, resource
from dylathleen.view.util.translation import I18n

DARK_ORANGE = '#FF4500'


# action ids
ACTION_APPLY_FILTERS = 1
ACTION_SEARCH = 2
ACTION_INSTALL = 3
ACTION_UNINSTALL = 4
ACTION_INFO = 5
ACTION_HISTORY = 6
ACTION_DOWNGRADE = 7
ACTION_UPGRADE = 8
ACTION_LAUNCH = 9
ACTION_CUSTOM_ACTION = 10
ACTION_SCREENSHOTS = 11
ACTION_IGNORE_UPDATES = 12
ACTION_REFRESH = 13
ACTION_UNINSTALL_SELECTED = 14

# components ids
SEARCH_BAR = 1
BT_INSTALLED = 2
BT_REFRESH = 3
BT_UPGRADE = 5
CHECK_INSTALLED = 6
CHECK_UPDATES = 7
CHECK_APPS = 8
TYPE_NAVIGATOR = 9
CHECK_VERIFIED = 10
INP_NAME = 12
CHECK_DETAILS = 13
BT_SETTINGS = 14
BT_CUSTOM_ACTIONS = 15
BT_ABOUT = 16

# component groups ids
GROUP_FILTERS = 1
GROUP_VIEW_INSTALLED = 2
GROUP_VIEW_SEARCH = 3
GROUP_UPPER_BAR = 4
GROUP_LOWER_BTS = 5


class ViewButton(QPushButton):
    # The stylesheet reserves the chevron in the right padding. Qt 5 also
    # subtracts a menu indicator from the icon + text label when painting it.
    GAP = 6

    def _label_width(self):
        metrics = self.fontMetrics()
        return self.iconSize().width() + self.GAP + max(metrics.horizontalAdvance(self.text()),
                                                        metrics.boundingRect(self.text()).width())

    def _label_rect(self, option):
        # With a styled menu indicator, newer Qt 5 versions return native
        # margins instead of QSS padding for the button contents.
        label_option = QStyleOptionButton(option)
        label_option.features &= ~QStyleOptionButton.HasMenu
        return self.style().subElementRect(QStyle.SE_PushButtonContents, label_option, self)

    def sizeHint(self):
        size = super().sizeHint()
        option = QStyleOptionButton()
        self.initStyleOption(option)
        option.rect = QRect(option.rect.topLeft(), size)
        contents = self._label_rect(option)
        size.setWidth(max(size.width(), option.rect.width() - contents.width() + self._label_width()))
        return size

    def paintEvent(self, event):
        option = QStyleOptionButton()
        self.initStyleOption(option)
        contents = self._label_rect(option)
        option.icon, option.text = QIcon(), ''
        painter = QPainter(self)
        self.style().drawControl(QStyle.CE_PushButton, option, painter, self)
        x = contents.x() + (contents.width() - self._label_width()) // 2
        icon = QRect(x, contents.y(), self.iconSize().width(), contents.height())
        self.icon().paint(painter, icon, Qt.AlignCenter, QIcon.Normal if self.isEnabled() else QIcon.Disabled)
        contents.setLeft(x + self.iconSize().width() + self.GAP)
        painter.setPen(self.palette().buttonText().color())
        painter.drawText(contents, Qt.AlignLeft | Qt.AlignVCenter, self.text())


class WorkspaceGrid(QGridLayout):
    """Leave room for wrapped controls before assigning spare height to the log."""

    def setGeometry(self, rect):
        window = self.parentWidget()
        if hasattr(window, 'operation_area'):
            width = rect.width() - window.navigator.width()
            minimum = window.operation_area.minimumSizeHint().height()
            # At narrow widths the filter and command rows wrap. Consume vertical
            # padding before letting those rows overlap the table or pagination.
            content = window.table_container.parentWidget().layout()
            gaps = 2 if window.pager.isHidden() else 3
            _, top, _, bottom = content.getContentsMargins()
            padding = top + bottom + gaps * content.spacing()
            content_width = width if window.inspector.isHidden() else width - window.inspector.width()
            required = content.heightForWidth(content_width) - padding
            room = max(0, rect.height() - minimum - required)
            scale = min(1, room / (14 + 9 + gaps * 10))
            margins = (15, int(14 * scale), 15, int(9 * scale))
            spacing = int(10 * scale)
            if content.getContentsMargins() != margins:
                content.setContentsMargins(*margins)
            if content.spacing() != spacing:
                content.setSpacing(spacing)
            available = rect.height() - window.workspace.heightForWidth(width)
            maximum = max(minimum, available)
            if window.operation_area.maximumHeight() != maximum:
                window.operation_area.setMaximumHeight(maximum)
        super().setGeometry(rect)


class ManageWindow(QWidget):
    NAVIGATOR_WIDTH = 200
    COMPACT_NAVIGATOR_WIDTH = 52
    PREFERRED_SIZE = QSize(1120, 650)
    MIN_WORKSPACE_HEIGHT = 420
    VIEW_MODE_KEY = 'manage_window_view'

    signal_user_res = pyqtSignal(bool)
    signal_stop_notifying = pyqtSignal()

    def __init__(self, i18n: I18n, icon_cache: MemoryCache, manager: SoftwareManager, config: dict,
                 context: ApplicationContext, http_client: HttpClient, logger: logging.Logger, icon: QIcon):
        super(ManageWindow, self).__init__()
        self.setObjectName('manage_window')
        self.setWindowTitle(get_profile().title)
        self._geometry_pending = True
        self._launch_position = QCursor.pos()
        self._screen = None
        self._work_area: Optional[QRect] = None
        window_settings = qt_utils.window_settings()
        saved_mode = window_settings.value(self.VIEW_MODE_KEY)
        self._view_mode = saved_mode if saved_mode in ('compact', 'full') else 'normal'
        self.comp_manager = QtComponentsManager()
        self.i18n = i18n
        self.logger = logger
        self.manager = manager
        self.working = False  # restrict the number of threaded actions
        self._search_types = None
        self.installed_loaded = False  # used to control the state when the interface is set to not load the apps on startup
        self.pkgs = []  # packages current loaded in the table
        self.pkgs_available = []  # all packages loaded in memory
        self.pkgs_installed = []  # cached installed packages
        self._excluded_updates: Set[PackageKey] = set()
        self.page_index = 0
        self.matched_packages = []
        self.display_limit = config['ui']['table']['max_displayed'] or 0
        self.icon_cache = icon_cache
        self.config = config
        self.context = context
        self.http_client = http_client

        self.icon_app = icon
        self.setWindowIcon(self.icon_app)

        layout = WorkspaceGrid(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.setRowStretch(0, 1)
        layout.setColumnStretch(1, 1)
        # One minimum across both rows keeps opening the log from growing the window.
        # It reserves no space for the panel while the log is closed.
        # Reserve the extra line height of the heading, controls, status and
        # progress labels up front when a larger desktop font is in use.
        self._workspace_height = self.MIN_WORKSPACE_HEIGHT
        self._workspace_minimum = QSpacerItem(0, self._workspace_height, QSizePolicy.Minimum, QSizePolicy.Minimum)
        layout.addItem(self._workspace_minimum, 0, 1, 2, 1)
        self.navigator = QWidget(self)
        self.navigator.setObjectName('navigator')
        navigation = QVBoxLayout(self.navigator)
        navigation.setContentsMargins(10, 14, 11, 10)
        navigation.setSpacing(3)

        self.workspace = QWidget()
        self.workspace.setObjectName('workspace')
        workspace = QVBoxLayout(self.workspace)
        workspace.setContentsMargins(0, 0, 0, 0)
        workspace.setSpacing(0)
        layout.addWidget(self.workspace, 0, 1)

        overview = QLabel(i18n['manage_window.navigator.overview'].upper())
        overview.setProperty('nav_heading', True)
        navigation.addWidget(overview)
        navigation.addSpacing(3)

        self.installed_button = QPushButton(i18n['manage_window.bt.installed.text'].capitalize())
        self.installed_button.setObjectName('bt_installed')
        self.installed_button.setAccessibleName(self.installed_button.text())
        self.installed_button.setCursor(Qt.PointingHandCursor)
        self.installed_button.setToolTip(i18n['manage_window.bt.installed.tooltip'])
        self.installed_button.clicked.connect(self._open_applications)
        self.installed_button.setCheckable(True)
        self.installed_button.setChecked(True)
        self.installed_button.setEnabled(False)
        navigation.addWidget(self.installed_button)
        self.comp_manager.register_component(BT_INSTALLED, self.installed_button)

        content = QWidget()
        content.setObjectName('workspace_content')
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(15, 14, 15, 9)
        content_layout.setSpacing(10)
        panes = QHBoxLayout()
        panes.setSpacing(0)
        panes.addWidget(content, 1)
        workspace.addLayout(panes, 1)

        heading_row = QHBoxLayout()
        heading_row.setSpacing(16)
        content_layout.addLayout(heading_row)
        heading = ElidedLabel(i18n['manage_window.workspace.heading'])
        heading.setObjectName('workspace_heading')
        # The search field keeps its placeholder first. The heading yields its width and elides.
        heading.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        heading_row.addWidget(heading, 3)
        self.search_bar = QSearchBar(search_callback=self.search)
        self.search_bar.setObjectName('catalogue_search')
        self.search_bar.search_left_corner.hide()
        self.search_bar.set_placeholder(i18n['manage_window.catalogue_search'])
        self.search_bar.set_tooltip(i18n['window_manage.search_bar.tooltip'])
        self.search_bar.set_button_tooltip(i18n['window_manage.search_bar.button_tooltip'])
        self.search_bar.inp_search.setAccessibleName(i18n['manage_window.catalogue_search'])
        self.search_bar.search_button.setAccessibleName(i18n['window_manage.search_bar.button_tooltip'])
        self.search_bar.setMaximumWidth(360)
        heading_row.addWidget(self.search_bar, 2, Qt.AlignVCenter)
        self.comp_manager.register_component(SEARCH_BAR, self.search_bar)

        self.view_button = ViewButton(i18n['manage_window.view'])
        self.view_button.setObjectName('view_mode')
        self.view_button.setCursor(Qt.PointingHandCursor)
        view_menu = QMenu(self.view_button)
        view_menu.setObjectName('view_mode_menu')
        self.view_button.setMenu(view_menu)
        view_modes = QActionGroup(view_menu)
        self.view_actions = {}
        for mode in ('normal', 'compact', 'full'):
            title = i18n[f'manage_window.view.{mode}']
            action = view_menu.addAction(title)
            action.setCheckable(True)
            self.view_actions[mode] = action
            view_modes.addAction(action)
            # Qt uses the icon slot for the mode glyph. Put the check in the shortcut column.
            action.toggled.connect(lambda checked, item=action, label=title:
                                   item.setText(f'{label}\t✓' if checked else label))
            action.triggered.connect(lambda _checked, selected=mode: self._change_view(selected))
        heading_row.addWidget(self.view_button)

        controls = QWidget()
        controls.setObjectName('workspace_controls')
        controls_layout = FlowLayout(controls, spacing=8)
        content_layout.addWidget(controls)
        self.toolbar_filters = QWidget()
        self.toolbar_filters.setObjectName('table_filters')
        filters = FlowLayout(self.toolbar_filters)
        controls_layout.addWidget(self.toolbar_filters)

        self.check_updates = QCheckBox()
        self.check_updates.setObjectName('check_updates')
        self.check_updates.setCursor(QCursor(Qt.PointingHandCursor))
        self.check_updates.setText(self.i18n['updates'].capitalize())
        self.check_updates.stateChanged.connect(self._handle_updates_filter)
        self.comp_manager.register_component(CHECK_UPDATES, self.check_updates)

        self.check_installed = QCheckBox()
        self.check_installed.setObjectName('check_installed')
        self.check_installed.setCursor(QCursor(Qt.PointingHandCursor))
        self.check_installed.setText(self.i18n['manage_window.checkbox.only_installed'])
        self.check_installed.setChecked(False)
        self.check_installed.stateChanged.connect(self._handle_filter_only_installed)
        self.comp_manager.register_component(CHECK_INSTALLED, self.check_installed)

        self.check_apps = QCheckBox()
        self.check_apps.setObjectName('check_apps')
        self.check_apps.setCursor(QCursor(Qt.PointingHandCursor))
        self.check_apps.setText(self.i18n['manage_window.checkbox.only_apps'])
        self.check_apps.setChecked(True)
        self.check_apps.stateChanged.connect(self._handle_filter_only_apps)
        self.comp_manager.register_component(CHECK_APPS, self.check_apps)

        self.check_verified = QCheckBox()
        self.check_verified.setObjectName('check_verified')
        self.check_verified.setCursor(QCursor(Qt.PointingHandCursor))
        self.check_verified.setText(self.i18n['manage_window.checkbox.only_verified'])
        self.check_verified.setChecked(False)
        self.check_verified.stateChanged.connect(self._handle_filter_only_verified)
        self.comp_manager.register_component(CHECK_VERIFIED, self.check_verified)

        self.type_navigator = PackageTypeList(i18n['manage_window.navigator.all_types'],
                                              i18n['manage_window.navigator.formats'])
        self.type_navigator.currentItemChanged.connect(self._handle_type_filter)
        formats = QWidget()
        formats.setObjectName('navigator_formats')
        formats_layout = QVBoxLayout(formats)
        formats_layout.setContentsMargins(0, 8, 0, 0)
        formats_layout.setSpacing(7)
        formats_heading = QLabel(i18n['manage_window.navigator.formats'].upper())
        formats_heading.setProperty('nav_heading', True)
        formats_heading.setBuddy(self.type_navigator)
        formats_layout.addWidget(formats_heading)
        formats_layout.addWidget(self.type_navigator)
        navigation.addWidget(formats)
        formats.hide()
        navigation.addStretch()
        self.comp_manager.register_component(TYPE_NAVIGATOR, formats)

        self.input_name = QSearchBar(search_callback=self.begin_apply_filters)
        self.input_name.setObjectName('name_filter')
        self.input_name.search_left_corner.hide()
        self.input_name.set_placeholder(self.i18n['manage_window.name_filter.placeholder'])
        self.input_name.set_tooltip(self.i18n['manage_window.name_filter.tooltip'])
        self.input_name.set_button_tooltip(self.i18n['manage_window.name_filter.button_tooltip'])
        self.input_name.inp_search.setAccessibleName(i18n['manage_window.name_filter.placeholder'])
        self.input_name.search_button.setAccessibleName(i18n['manage_window.name_filter.button_tooltip'])
        self.comp_manager.register_component(INP_NAME, self.input_name)

        for control in (self.input_name, self.check_updates, self.check_installed,
                        self.check_apps, self.check_verified):
            filters.addWidget(control)

        commands = QWidget()
        commands.setObjectName('workspace_commands')
        commands_layout = FlowLayout(commands)
        controls_layout.addWidget(commands)
        controls_layout.setAlignment(commands, Qt.AlignRight)

        bt_ref = QPushButton()
        bt_ref.setObjectName('bt_refresh')
        bt_ref.setCursor(QCursor(Qt.PointingHandCursor))
        bt_ref.setToolTip(i18n['manage_window.bt.refresh.tooltip'])
        bt_ref.setText(self.i18n['manage_window.bt.refresh.text'])
        bt_ref.clicked.connect(lambda: self.begin_refresh_packages(manual=True))
        commands_layout.addWidget(bt_ref)
        self.comp_manager.register_component(BT_REFRESH, bt_ref)

        self.bt_upgrade = QPushButton()
        self.bt_upgrade.setObjectName('bt_upgrade')
        self.bt_upgrade.setCursor(QCursor(Qt.PointingHandCursor))
        self.bt_upgrade.setToolTip(i18n['manage_window.bt.upgrade.tooltip'])
        self.bt_upgrade.setText(i18n['manage_window.bt.upgrade.text'])
        self.bt_upgrade.clicked.connect(self.upgrade_selected)
        commands_layout.addWidget(self.bt_upgrade)
        self.comp_manager.register_component(BT_UPGRADE, self.bt_upgrade)

        self.table_container = QWidget()
        self.table_container.setObjectName('table_container')
        self.table_container.setContentsMargins(0, 0, 0, 0)
        self._upgrade_confirmation = None
        self._action_scroll = self._plan_scroll = None
        self.table_container.setLayout(QStackedLayout())
        self.table_container.layout().setContentsMargins(0, 0, 0, 0)

        self.table_apps = PackagesTable(parent=self,
                                        icon_cache=self.icon_cache,
                                        download_icons=bool(self.config['download']['icons']),
                                        manager=self.manager, internet_checker=context.internet_checker,
                                        logger=logger)
        self._normal_sort = PackageSort.load(window_settings)
        self._sort = self._normal_sort
        self._catalogue_query = ''
        self._settings_refresh = False
        self._after_refresh = None
        self._queries = ('', '')
        self._saved_table = load_table_state(window_settings)
        header = self.table_apps.horizontalHeader()
        header.setSectionsClickable(True)
        header.sectionClicked.connect(self._sort_by_column)
        self._show_sort_indicator()
        self._pending_metadata = []
        self._order_dirty = False
        self._metadata_sort = QTimer(self, singleShot=True)
        self._metadata_sort.timeout.connect(self._resort_metadata)
        self.table_apps.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Ignored)
        self.table_container.layout().addWidget(self.table_apps)

        content_layout.addWidget(self.table_container, 1)
        self.inspector = PackageInspector(self.table_apps, i18n)
        self.inspector.summary.configure(self.manager)
        panes.addWidget(self.inspector)
        self.inspector.shortcut.connect(self._open_inventory)
        self.table_apps.activePackageChanged.connect(self.inspector.render)
        self.table_apps.activePackageUpdated.connect(lambda: self.inspector.render(force=True))

        self.pager = QWidget()
        self.pager.setObjectName('pager')
        pager_layout = QHBoxLayout(self.pager)
        pager_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.addWidget(self.pager, alignment=Qt.AlignRight)
        self.previous_page = QToolButton()
        self.previous_page.setArrowType(Qt.LeftArrow)
        self.previous_page.setToolTip(self.i18n['pagination.previous'])
        self.previous_page.setAccessibleName(self.previous_page.toolTip())
        self.previous_page.clicked.connect(lambda: self._change_page(-1))
        pager_layout.addWidget(self.previous_page)
        self.label_displayed = QLabel()
        self.label_displayed.setObjectName('apps_displayed')
        self.label_displayed.setCursor(QCursor(Qt.WhatsThisCursor))
        self.label_displayed.setToolTip(self.i18n['manage_window.label.apps_displayed.tip'])
        pager_layout.addWidget(self.label_displayed)
        self.next_page = QToolButton()
        self.next_page.setArrowType(Qt.RightArrow)
        self.next_page.setToolTip(self.i18n['pagination.next'])
        self.next_page.setAccessibleName(self.next_page.toolTip())
        self.next_page.clicked.connect(lambda: self._change_page(1))
        pager_layout.addWidget(self.next_page)
        self.pager.hide()

        self.operation_area = QWidget(self)
        self.operation_area.setObjectName('operation_area')
        self.operation_area.setAttribute(Qt.WA_StyledBackground)
        operation_layout = QVBoxLayout(self.operation_area)
        operation_layout.setContentsMargins(15, 4, 15, 4)
        operation_layout.setSpacing(3)

        status_row = QHBoxLayout()
        self.label_status = ElidedLabel()
        self.label_status.setObjectName('label_status')
        self.label_status.setTextFormat(Qt.PlainText)
        self.label_status.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self._operation_notice = None
        self._operation_result = None
        self._change_status()
        status_row.addWidget(self.label_status, 1)

        self.check_details = QCheckBox()
        self.check_details.setObjectName('check_details')
        self.check_details.setCursor(QCursor(Qt.PointingHandCursor))
        self.check_details.setText(i18n['manage_window.checkbox.show_details'])
        self.check_details.stateChanged.connect(self._handle_console)
        self.check_details.hide()
        status_row.addWidget(self.check_details)
        self.comp_manager.register_component(CHECK_DETAILS, self.check_details)

        self.textarea_details = OperationLog(window_settings)
        self.log_divider = LogDivider(self.textarea_details)
        operation_layout.addWidget(self.log_divider)
        self.log_divider.hide()
        self.textarea_details.hide()

        self.label_substatus = QLabel()
        self.label_substatus.setObjectName('label_substatus')
        self.label_substatus.setCursor(QCursor(Qt.WaitCursor))
        self.label_substatus.setWordWrap(True)
        self.label_substatus.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.label_substatus.hide()
        operation_layout.addWidget(self.label_substatus)

        self.thread_update = self._bind_async_action(UpgradeSelected(manager=self.manager, i18n=self.i18n,
                                                                     internet_checker=context.internet_checker,
                                                                     parent_widget=self),
                                                     finished_call=self._finish_upgrade_selected)
        self.thread_refresh = self._bind_async_action(RefreshApps(i18n, self.manager), finished_call=self._finish_refresh_packages, only_finished=True)
        self.thread_uninstall = self._bind_async_action(UninstallPackage(self.manager, self.icon_cache, self.i18n), finished_call=self._finish_uninstall)
        self.thread_uninstall_selected = self._bind_async_action(
            UninstallSelected(self.manager, self.icon_cache, self.i18n), finished_call=self._finish_uninstall_selected)
        self.thread_show_info = self._bind_async_action(ShowPackageInfo(i18n, self.manager), finished_call=self._finish_show_info)
        self.thread_show_history = self._bind_async_action(ShowPackageHistory(self.manager, self.i18n), finished_call=self._finish_show_history)
        self.thread_search = self._bind_async_action(SearchPackages(i18n, self.manager), finished_call=self._finish_search, only_finished=True)
        self.thread_downgrade = self._bind_async_action(DowngradePackage(self.manager, self.i18n), finished_call=self._finish_downgrade)
        self.thread_launch = self._bind_async_action(LaunchPackage(i18n, self.manager), finished_call=self._finish_launch_package, only_finished=False)
        self.thread_custom_action = self._bind_async_action(CustomAction(manager=self.manager, i18n=self.i18n), finished_call=self._finish_execute_custom_action)
        self.thread_screenshots = self._bind_async_action(ShowScreenshots(i18n, self.manager), finished_call=self._finish_show_screenshots)

        self.thread_apply_filters = ApplyFilters(i18n=i18n, logger=logger)
        self.thread_apply_filters.signal_finished.connect(self._finish_apply_filters)

        self.thread_install = InstallPackage(manager=self.manager, icon_cache=self.icon_cache, i18n=self.i18n)
        self._bind_async_action(self.thread_install, finished_call=self._finish_install)

        self.thread_notify_pkgs_ready = NotifyPackagesReady()
        self.thread_notify_pkgs_ready.signal_changed.connect(self._update_package_data)
        self.signal_stop_notifying.connect(self.thread_notify_pkgs_ready.stop_working)

        self.thread_ignore_updates = IgnorePackageUpdates(i18n=i18n, manager=self.manager)
        self._bind_async_action(self.thread_ignore_updates, finished_call=self.finish_ignore_updates)

        self.custom_actions = list(manager.gen_custom_actions())
        backend = QPushButton(i18n['manage_window.backend_actions_menu'])
        backend.setObjectName('backend_button')
        backend.setAccessibleName(backend.text())
        backend.setToolTip(backend.text())
        backend.setCursor(Qt.PointingHandCursor)
        backend.clicked.connect(self.show_backend_actions)
        backend.setVisible(bool(self.custom_actions))
        navigation.addWidget(backend)
        self.comp_manager.register_component(BT_CUSTOM_ACTIONS, backend)

        settings = QPushButton(i18n['settings'].capitalize())
        settings.setObjectName('settings')
        settings.setAccessibleName(settings.text())
        settings.setCursor(Qt.PointingHandCursor)
        settings.setToolTip(i18n['manage_window.bt_settings.tooltip'])
        settings.clicked.connect(self.show_settings)
        navigation.addWidget(settings)
        self.comp_manager.register_component(BT_SETTINGS, settings)

        self.about_button = QPushButton(i18n['manage_window.settings.about'])
        self.about_button.setObjectName('about')
        self.about_button.setAccessibleName(self.about_button.text())
        self.about_button.setToolTip(self.about_button.text())
        self.about_button.setCursor(Qt.PointingHandCursor)
        navigation.addWidget(self.about_button)
        self.comp_manager.register_component(BT_ABOUT, self.about_button)
        self.about_button.clicked.connect(lambda: self.open_page(AboutPage))

        self.operation_progress = OperationProgressPanel(self.i18n, self)
        self.bt_cancel_action = self.operation_progress.cancel
        self.bt_cancel_action.clicked.connect(self._cancel_package_action)
        self._cancellable_action: Optional[AsyncAction] = None
        self._progress_run = None
        self._progress_sequence = 0
        self._bulk_progress = False
        self._action_label = ''
        self._cancel_label_key = None
        self._stop_requested = None
        operation_layout.addWidget(self.operation_progress)
        operation_layout.addWidget(self.textarea_details, 1)
        operation_layout.addLayout(status_row)

        self.filter_only_apps = True
        self.filter_only_verified = False
        self.type_filter = ALL_PACKAGE_TYPES
        self._focus_after_filter = None
        self.filter_updates = False
        self.filter_installed = False
        self._post_transaction_failed = None
        self.recent_uninstall = False

        self.first_refresh = True
        self._snapshot = None

        self.thread_warnings = ListWarnings(man=manager, i18n=i18n)
        self.thread_warnings.signal_warnings.connect(self._show_warnings)
        self.current_page = None
        self.search_performed = False

        self.thread_load_installed = NotifyInstalledLoaded()
        self.thread_load_installed.signal_loaded.connect(self._finish_loading_installed)
        self._register_groups()
        self._navigator_buttons = (self.installed_button, backend, settings, self.about_button)
        self._navigator_headings = (overview, formats_heading)
        focus_order = (
            self.installed_button, self.type_navigator, backend, settings, self.about_button,
            self.search_bar.inp_search, self.search_bar.search_button, self.view_button, self.input_name.inp_search,
            self.input_name.search_button, self.check_updates, self.check_installed, self.check_apps,
            self.check_verified, bt_ref, self.bt_upgrade, self.table_apps,
        )
        for before, after in zip(focus_order, focus_order[1:]):
            QWidget.setTabOrder(before, after)
        apply_workspace_style(self, config['ui']['theme'])
        self.fit_workspace_font()
        self._can_open_urls: Optional[bool] = None  # whether URLs can be opened in the browser

    def update_navigation_icons(self, colors):
        for mode, action in self.view_actions.items():
            action.setIcon(glyph_icon('view-' + mode, colors['text'], 20))
        self.view_button.setIconSize(QSize(20, 20))
        self.view_button.setIcon(self.view_actions[self._view_mode].icon())
        self.about_button.setIcon(glyph_icon('info', colors['muted']))

    def fit_workspace_font(self):
        # Recompute after a live font change as well as on first display.
        self._workspace_height = self.MIN_WORKSPACE_HEIGHT + 6 * max(0, self.fontMetrics().height() - 17)
        table = self.table_apps
        table.setMinimumHeight(table.horizontalHeader().sizeHint().height()
                               + table.verticalHeader().defaultSectionSize()
                               + table.horizontalScrollBar().sizeHint().height() + 2 * table.frameWidth())
        table._schedule_layout()
        self._apply_view()

    def _change_view(self, mode: str):
        if mode == self._view_mode:
            return
        self._view_mode = mode
        self._apply_view()
        settings = qt_utils.window_settings()
        if settings is not None:
            settings.setValue(self.VIEW_MODE_KEY, self._view_mode)
            settings.sync()

    def _apply_view(self):
        compact = self._view_mode == 'compact'
        full = self._view_mode == 'full'
        self.view_actions[self._view_mode].setChecked(True)
        self.view_button.setIcon(self.view_actions[self._view_mode].icon())
        self.table_container.setMinimumWidth(self.table_apps.MIN_FULL_WIDTH if full else 0)
        # The inspector offers the row operations in the full view. Launch and update marks stay in the table.
        self.table_apps.set_row_actions_visible(not full)
        if getattr(self, '_snapshot', None) is not None:
            self._snapshot.set_mode(not full)
        self.inspector.setVisible(full)
        if full:
            self.inspector.render(force=True)
        else:
            self.inspector.active = None
        layout = self.navigator.layout()
        margins = (6, 14, 7, 10) if compact else (10, 14, 11, 10)
        layout.setContentsMargins(*margins)
        for heading in self._navigator_headings:
            heading.setVisible(not compact)
        for button in self._navigator_buttons:
            button.setProperty('compact', compact)
            button.setText('' if compact else button.accessibleName())
            button.style().unpolish(button)
            button.style().polish(button)
        self.type_navigator.set_compact(compact)
        width = self.COMPACT_NAVIGATOR_WIDTH
        if not compact:
            labels = self._navigator_buttons + self._navigator_headings
            width = max(self.NAVIGATOR_WIDTH,
                        max(widget.sizeHint().width() for widget in labels) + margins[0] + margins[2])
        self.navigator.setFixedWidth(width)
        grid = self.layout()
        grid.removeWidget(self.navigator)
        grid.removeWidget(self.operation_area)
        grid.addWidget(self.navigator, 0, 0, 1 if compact else 2, 1)
        grid.addWidget(self.operation_area, 1, 0 if compact else 1, 1, -1)
        # Propagate pane minimums before fitting the outer frame to a new screen.
        self.table_container.parentWidget().layout().activate()
        self.workspace.layout().activate()
        self.layout().invalidate()
        self.layout().activate()
        self._fit_to_work_area()

    def _register_groups(self):
        common_filters = (CHECK_APPS, CHECK_VERIFIED, CHECK_UPDATES, TYPE_NAVIGATOR, INP_NAME)
        self.comp_manager.register_group(GROUP_FILTERS, False, CHECK_INSTALLED, *common_filters)

        self.comp_manager.register_group(GROUP_VIEW_SEARCH, False,
                                         CHECK_INSTALLED, CHECK_VERIFIED, TYPE_NAVIGATOR, INP_NAME,
                                         BT_INSTALLED)

        self.comp_manager.register_group(GROUP_VIEW_INSTALLED, False,
                                         BT_REFRESH, BT_UPGRADE,  # buttons
                                         *common_filters)

        self.comp_manager.register_group(GROUP_UPPER_BAR, False,
                                         CHECK_APPS, CHECK_VERIFIED, CHECK_UPDATES, CHECK_INSTALLED,
                                         TYPE_NAVIGATOR, INP_NAME, BT_INSTALLED, BT_REFRESH, BT_UPGRADE)

        self.comp_manager.register_group(GROUP_LOWER_BTS, False, BT_CUSTOM_ACTIONS,
                                         BT_SETTINGS, BT_ABOUT)

    def update_custom_actions(self):
        self.custom_actions = [a for a in self.manager.gen_custom_actions()]

    def _update_process_progress(self, event):
        if event.run is not self._progress_run or self._progress_run is None or event.sequence <= self._progress_sequence:
            return
        self._progress_sequence = event.sequence
        self.operation_progress.render(event.current, event.queue)
        if event.queue is not None and event.queue.total > 1:
            self._bulk_progress = True
            title = self._action_label
            if event.current.label and event.current.label != title:
                title += ' ' + event.current.label
            if self.label_status.text() != title + '...':
                self._change_status(title)
        if self._cancellable_action and not self._stop_requested:
            key = self.operation_progress.stop_action(event.current, event.queue, self._cancel_label_key)
            self._set_stop_button(key)

    def _set_stop_button(self, key):
        self._stop_key = key
        button = self.bt_cancel_action
        button.setEnabled(bool(key))
        button.setText(self.i18n[key or 'operation.cancel'])
        hint = '' if key else self.i18n['operation.unavailable']
        button.setToolTip(hint)
        button.setAccessibleDescription(hint)
        button.show()

    def _change_status(self, status: str = None):
        result = self._operation_result if not status else None
        if status:
            tone = 'active'
        elif not result or result[1] == 'success':
            tone = 'success'
        else:
            tone = {'failed': 'error', 'cancelled': 'neutral'}.get(result[1], 'warning')
        if self.label_status.property('tone') != tone:
            self.label_status.setProperty('tone', tone)
            self.label_status.style().unpolish(self.label_status)
            self.label_status.style().polish(self.label_status)
        if status:
            self.label_status.setText(status + '...')
            self.label_status.setCursor(QCursor(Qt.WaitCursor))
        else:
            self.label_status.setText(result[0] if result else '● ' + self.i18n['manage_window.status.ready'])
            self.label_status.unsetCursor()
        self.label_status.setToolTip(f'<qt>{escape(result[0])}</qt>' if result else '')

    def _set_table_enabled(self, enabled: bool):
        self.inspector.setEnabled(enabled)
        self.pager.setEnabled(enabled)
        self.table_apps.setEnabled(enabled)
        if enabled:
            self.table_container.unsetCursor()
            pending, self._pending_metadata = self._pending_metadata, []
            for pkg in pending:
                self._update_package_data(pkg)
            if self._order_dirty:
                self._metadata_sort.start(100)
        else:
            self.table_container.setCursor(QCursor(Qt.WaitCursor))

    def begin_apply_filters(self, keep_page=False, *, focus_after=None):
        self._keep_filter_page = keep_page
        if not keep_page:
            self.page_index = 0
        self.stop_notifying_package_states()
        self._focus_after_filter = focus_after

        self._begin_action(action_label=self.i18n['manage_window.status.filtering'],
                           action_id=ACTION_APPLY_FILTERS)
        self.comp_manager.disable_visible_from_groups(GROUP_UPPER_BAR, GROUP_LOWER_BTS)
        self.comp_manager.set_component_read_only(INP_NAME, True)

        self.thread_apply_filters.pkgs = self.pkgs_available
        self.thread_apply_filters.filters = self._gen_filters()
        self.thread_apply_filters.start()
        self.setFocus(Qt.NoFocusReason)

    def stop_notifying_package_states(self):
        if self.thread_notify_pkgs_ready.isRunning():
            self.signal_stop_notifying.emit()
            self.thread_notify_pkgs_ready.wait(1000)

    def _finish_apply_filters(self, selection: PackageSelection):
        self.thread_apply_filters.wait()
        self._update_table(selection, self.thread_apply_filters.filters.name, self._keep_filter_page)

        self._finish_action(ACTION_APPLY_FILTERS)
        self.update_bt_upgrade(selection.installed_only)
        focus, self._focus_after_filter = self._focus_after_filter, None
        if focus is not None and focus.isVisible() and focus.isEnabled() and QApplication.focusWidget() in (self, None):
            focus.setFocus()

    def _bind_async_action(self, action: AsyncAction, finished_call, only_finished: bool = False) -> AsyncAction:
        action.signal_finished.connect(finished_call)

        if not only_finished:
            action.signal_confirmation.connect(self._ask_confirmation)
            action.signal_output.connect(self._update_action_output)
            if isinstance(action, (UpgradeSelected, InstallPackage, UninstallPackage, UninstallSelected, DowngradePackage,
                                   CustomAction, LaunchPackage, IgnorePackageUpdates)):
                action.signal_message.connect(self._operation_message)
            else:
                action.signal_message.connect(self._show_message)
            action.signal_status.connect(self._change_label_status)
            action.signal_substatus.connect(self._change_label_substatus)
            action.signal_operation_progress.connect(self._update_process_progress)
            action.signal_root_password.connect(self._pause_and_ask_root_password)

            self.signal_user_res.connect(action.confirm)

        return action

    def _ask_confirmation(self, msg: dict):
        extra_widgets = [to_widget(comp=c, i18n=self.i18n) for c in msg['components']] if msg.get('components') else None
        body = msg['body']
        tone = MessageType.INFO
        if self._operation_notice:
            # Keep validation feedback visible when a worker reopens its form.
            notice, tone = self._operation_notice
            notice = escape(notice).replace('\n', '<br>')
            body = f'<p>{notice}</p>' + (body or '')
            self._operation_notice = None
        if any(isinstance(widget, UpgradePreviewQt) for widget in extra_widgets or ()):
            worker = self.sender()
            if worker.should_stop():
                worker.confirm(False)
                return
            page = UpgradeConfirmation(msg, body, extra_widgets, self.i18n)
            self._plan_scroll = self._action_scroll
            self._upgrade_confirmation = page
            stack = self.table_container.layout()
            stack.addWidget(page)
            stack.setCurrentWidget(page)
            self.bt_cancel_action.hide()
            page.answered.connect(lambda accepted: self._answer_upgrade(page, worker, accepted))
            page.setFocus()
            return

        diag = ConfirmationDialog(title=msg['title'],
                                  body=body,
                                  i18n=self.i18n,
                                  widgets=extra_widgets,
                                  confirmation_label=msg['confirmation_label'],
                                  deny_label=msg['deny_label'],
                                  deny_button=msg['deny_button'],
                                  window_cancel=msg['window_cancel'],
                                  confirmation_button=msg.get('confirmation_button', True),
                                  confirmation_icon_type=tone,
                                  min_width=msg.get('min_width'),
                                  min_height=msg.get('min_height'),
                                  max_width=msg.get('max_width'),
                                  count_selected=msg.get('count_selected', False),
                                  scroll_content=msg.get('scroll_content', True),
                                  reverse_button_order=msg.get('reverse_button_order', False))
        diag.ask()
        res = diag.confirmed
        self.signal_user_res.emit(res)

    def _answer_upgrade(self, page, worker, accepted):
        if self._upgrade_confirmation is not page:
            return
        self._upgrade_confirmation = None
        stack = self.table_container.layout()
        stack.setCurrentWidget(self.table_apps)
        stack.removeWidget(page)
        page.deleteLater()
        worker.confirm(accepted)

    def _pause_and_ask_root_password(self):
        action = self.sender()
        valid, password = RootDialog.ask_password(self.context, i18n=self.i18n, comp_manager=self.comp_manager,
                                                  cache_password=not isinstance(action, UpgradeSelected))

        action.set_root_password(valid, password)

    def _operation_message(self, msg):
        text = description_text(msg['body'] or '') or msg['title']
        self._operation_notice = (text, msg['type']) if msg['type'] != MessageType.INFO else None
        self._log_diagnostic(text)

    def _log_diagnostic(self, text):
        # Some backends also print the same diagnostic just before show_message.
        if self.textarea_details.document().lastBlock().text() != text:
            self._update_action_output(text)

    def _show_message(self, msg: dict):
        dialog.show_message(title=msg['title'], body=msg['body'], type_=msg['type'])

    def _show_warnings(self, warnings: List[str]):
        if warnings:
            dialog.show_message(title=self.i18n['warning'].capitalize(), body='<p>{}</p>'.format('<br/><br/>'.join(warnings)), type_=MessageType.WARNING)

    def showEvent(self, event: Optional[QShowEvent]) -> None:
        if self._geometry_pending:
            self._place_on_launch_screen()
            self._geometry_pending = False
        super().showEvent(event)
        if not self.thread_warnings.isFinished():
            self.thread_warnings.start()

    def _place_on_launch_screen(self):
        screen = QApplication.screenAt(self._launch_position) or QApplication.primaryScreen()
        self._work_area = screen.availableGeometry()
        restored = qt_utils.restore_window_geometry(self)
        saved_frame = self.frameGeometry()
        saved_size = self.normalGeometry().size() if restored else self.PREFERRED_SIZE
        state = self.windowState()
        normal_state = state & ~(Qt.WindowMaximized | Qt.WindowFullScreen)
        if state != normal_state:
            self.setWindowState(normal_state)

        handle = self.windowHandle()
        if handle is not None and handle.screen() != screen:
            handle.setScreen(screen)
        self.resize(saved_size.boundedTo(self._work_area.size()))
        if restored and screen.geometry().contains(saved_frame.center()):
            self.move(saved_frame.topLeft())
        else:
            frame = self.frameGeometry()
            frame.moveCenter(self._work_area.center())
            self.move(frame.topLeft())
        self._fit_to_work_area()
        if state != normal_state:
            self.setWindowState(state)
        self._on_screen_changed(screen)
        if handle is not None:
            # X11 can report the initial and restored screens while mapping the
            # window. Fitting to either would undo the requested launch position.
            self._launch_size = self.size()
            handle.installEventFilter(self)

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Expose and watched is self.windowHandle() and watched.isExposed():
            watched.removeEventFilter(self)
            # Account for the new frame without undoing an explicit resize after show().
            if self.size() == self._launch_size or watched.screen() != self._screen:
                self._fit_to_work_area()
            watched.screenChanged.connect(self._on_screen_changed)
        return super().eventFilter(watched, event)

    def verify_warnings(self):
        self.thread_warnings.start()

    def _begin_loading_installed(self):
        if self.installed_loaded:
            self.table_apps.stop_file_downloader()
            self.search_bar.clear()
            self.input_name.set_text('')
            self._begin_action(self.i18n['manage_window.status.installed'])
            self._handle_console_option(False)
            self.comp_manager.set_components_visible(False)
            self.search_performed = False
            self.thread_load_installed.start()
        else:
            self.begin_refresh_packages()

    def _finish_loading_installed(self):
        self._finish_action()
        self.comp_manager.set_group_visible(GROUP_VIEW_INSTALLED, True)
        self.update_pkgs(new_pkgs=None, as_installed=True)
        self._hide_filters_no_packages()
        self._update_installed_button()
        self._set_lower_buttons_visible(True)

    def _update_installed_button(self):
        can_return = self.search_performed and bool(self._search_types)
        self.installed_button.setChecked(not self.search_performed)
        self.comp_manager.set_component_visible(BT_INSTALLED, True)
        self.comp_manager.set_component_enabled(BT_INSTALLED, can_return)

    def _hide_filters_no_packages(self):
        if not self.pkgs:
            self.comp_manager.set_group_visible(GROUP_FILTERS, False)
            self.comp_manager.set_component_visible(TYPE_NAVIGATOR, True)

    def _handle_updates_filter(self, status: int):
        self.filter_updates = status == 2
        self.begin_apply_filters()

    def _handle_filter_only_apps(self, status: int):
        self.filter_only_apps = status == 2
        self.begin_apply_filters()

    def _handle_filter_only_verified(self, status: int):
        self.filter_only_verified = status == 2
        self.begin_apply_filters()

    def _handle_filter_only_installed(self, status: int):
        self.filter_installed = status == 2
        self.begin_apply_filters()

    def _handle_type_filter(self, item, _previous):
        if item is not None:
            self.type_filter = item.data(Qt.UserRole)
            self.begin_apply_filters(focus_after=self.type_navigator if self.type_navigator.hasFocus() else None)

    def _update_package_data(self, pkg: PackageView):
        if not self.table_apps.isEnabled():
            self._pending_metadata.append(pkg)
            return
        if not any(row is pkg for row in self.matched_packages):
            return
        pkg.status = PackageViewStatus.READY
        pkg.description_pending = False
        self._order_dirty = True
        self._metadata_sort.start(100)
        if any(row is pkg for row in self.pkgs):
            self.table_apps.update_package(pkg)
            if self.table_apps.active_package() is pkg:
                self.inspector.render(force=True)

    def _fit_to_work_area(self):
        area = self._work_area
        if area is None or area.isEmpty():
            return
        frame = self.frameGeometry().size() - self.size()
        available = area.size() - frame
        height = min(self._workspace_height, available.height())
        if self._workspace_minimum.sizeHint().height() != height:
            self._workspace_minimum.changeSize(0, height, QSizePolicy.Minimum, QSizePolicy.Minimum)
            self.layout().invalidate()
            self.layout().activate()
        if self._view_mode == 'full':
            minimum = self.minimumSizeHint()
            if minimum.width() > available.width() or minimum.height() > available.height():
                self._view_mode = 'normal'
                self._apply_view()
                return
        if self.isMaximized() or self.isFullScreen() or self.isMinimized():
            return

        size = self.size().boundedTo(available)
        if size != self.size():
            self.resize(size)
        frame = self.frameGeometry()
        x = max(area.left(), min(frame.left(), area.right() - frame.width() + 1))
        y = max(area.top(), min(frame.top(), area.bottom() - frame.height() + 1))
        if (x, y) != (frame.x(), frame.y()):
            self.move(x, y)

    def _on_screen_changed(self, screen):
        if screen is None:
            return
        if screen != self._screen:
            if self._screen is not None:
                try:
                    self._screen.availableGeometryChanged.disconnect(self._on_work_area_changed)
                except RuntimeError:
                    # The prior screen can be destroyed when a display is disconnected.
                    pass
            self._screen = screen
            screen.availableGeometryChanged.connect(self._on_work_area_changed)
        self._on_work_area_changed(screen.availableGeometry())

    def _on_work_area_changed(self, area: QRect):
        self._work_area = area
        self._fit_to_work_area()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.WindowStateChange:
            QTimer.singleShot(0, self._fit_to_work_area)

    def _handle_console(self, checked: bool):
        self.log_divider.setVisible(bool(checked))
        self.textarea_details.setVisible(bool(checked))

    def _handle_console_option(self, enable: bool):
        if enable:
            self.textarea_details.clear()

        self.comp_manager.set_component_visible(CHECK_DETAILS, enable)
        if not enable:
            self.check_details.setChecked(False)
        self._handle_console(self.check_details.isChecked())

    def _show_pending_types(self):
        types = {name: {'label': NAMES[name], 'icon': ''} for name in self.inspector.summary.enabled}
        self.type_navigator.set_types(types, ALL_PACKAGE_TYPES)
        self.type_navigator.setEnabled(False)
        self.comp_manager.set_component_visible(TYPE_NAVIGATOR, bool(types))

    def _show_snapshot(self):
        rows = load_inventory(self.inspector.summary.enabled, prune=True)
        if rows:
            self._snapshot = SnapshotTable(rows, self.table_apps, self._saved_table.get('widths'), self.display_limit)
            stack = self.table_container.layout()
            stack.addWidget(self._snapshot)
            stack.setCurrentWidget(self._snapshot)
            self.previous_page.hide()
            self.next_page.hide()
            self.pager.show()

    def _hide_snapshot(self):
        if self._snapshot is not None:
            stack = self.table_container.layout()
            stack.setCurrentWidget(self.table_apps)
            stack.removeWidget(self._snapshot)
            self._snapshot.deleteLater()
            self._snapshot = None

    def begin_refresh_packages(self, pkg_types: Optional[Set[Type[SoftwarePackage]]] = None,
                               after_transaction: bool = False, *, manual: bool = False):
        self.table_apps.stop_file_downloader()
        if not self._settings_refresh:
            self.search_bar.clear()

        if self._post_transaction_failed is None:
            self._operation_result = None
            self._handle_console_option(False)
        elif not self.check_details.isChecked():
            self.comp_manager.set_component_visible(CHECK_DETAILS, False)
        self._begin_action(self.i18n['manage_window.status.refreshing'], action_id=ACTION_REFRESH)
        self.comp_manager.disable_visible()

        self.search_performed = False

        if self._snapshot is not None:
            self._hide_snapshot()
            self.pager.hide()
        self.inspector.summary.configure(self.manager)
        starting = not self.installed_loaded and not self.pkgs_available
        if not pkg_types and (starting or self._settings_refresh):
            self._show_pending_types()
            if starting:
                self._show_snapshot()
        if self._snapshot is not None:
            self.label_displayed.setText(self.i18n['inspector.saved'])
        self.inspector.summary.checking = True
        self.inspector.render(force=True)
        self.thread_refresh.pkg_types = pkg_types
        self.thread_refresh.after_transaction = after_transaction
        self.thread_refresh.manual = manual
        self.thread_refresh.start()

    def _finish_refresh_packages(self, res: dict, as_installed: bool = True):
        self._finish_action(ACTION_REFRESH)
        self._set_lower_buttons_visible(True)

        self.comp_manager.set_group_visible(GROUP_VIEW_INSTALLED, True)
        if as_installed:
            self.inspector.summary.record(res)
        failed = res['installed'] is None or (not res['installed'] and any(
            state in (InventoryState.FAILED, InventoryState.INCOMPLETE) for state in res.get('states', {}).values()))
        unavailable = res.get('states') and all(state == InventoryState.UNAVAILABLE
                                                 for state in res['states'].values())
        pending = not self.installed_loaded and (failed or unavailable or not as_installed)
        if self._snapshot is not None and (failed or unavailable):
            self.label_displayed.setText(self.i18n['inventory.stale'])
            self.comp_manager.set_component_visible(BT_UPGRADE, False)
        else:
            self.update_pkgs(res['installed'], as_installed=as_installed, types=res['types'],
                             keep_filters=self._settings_refresh)
            if as_installed:
                save_inventory(res)
        self._settings_refresh = False
        if as_installed:
            self.inspector.summary.save_checked(res)
            self.inspector.render(force=True)
        self._hide_filters_no_packages()
        if pending:
            self.installed_loaded = False
            self._show_pending_types()
        self._update_installed_button()

        if self._post_transaction_failed is not None:
            failed = self._post_transaction_failed
            self._post_transaction_failed = None
            self._show_console_checkbox_if_output()
            if failed:
                self._show_console_errors()

        if self.first_refresh:
            self.first_refresh = False
        self._resume_navigation()

    def load_without_packages(self):
        self._handle_console_option(False)
        self._finish_refresh_packages({'installed': None, 'types': None}, as_installed=False)

    def begin_uninstall(self, pkg: PackageView, cleanup=None):
        pwd, proceed = self._ask_root_password(SoftwareAction.UNINSTALL, pkg)

        if not proceed:
            return

        self._begin_action(action_label='{} {}'.format(self.i18n['manage_window.status.uninstalling'], pkg.model.name),
                           action_id=ACTION_UNINSTALL,
                           worker=self.thread_uninstall, package=pkg)
        self.comp_manager.set_groups_visible(False, GROUP_UPPER_BAR, GROUP_LOWER_BTS)
        self._handle_console_option(True)

        self.table_apps.icons.removing(True)
        self.thread_uninstall.cleanup = cleanup
        self.thread_uninstall.pkg = pkg
        self.thread_uninstall.root_pwd = pwd
        if label_key := package_cancel_label(pkg.model, uninstall=True):
            self._enable_cancel_action(self.thread_uninstall, label_key)
        self.thread_uninstall.start()

    def _finish_uninstall(self, res: dict):
        self.table_apps.icons.removing(False, res.get('removed'))
        self._finish_action(action_id=ACTION_UNINSTALL, result=res)
        pkg = res['pkg']
        self._write_operation_logs('uninstall', pkg)
        if res['success'] and self._can_notify_user():
            util.notify_user('{} ({}) {}'.format(pkg.model.name, pkg.model.get_type(), self.i18n['uninstalled']))

        self._finish_installation_change(pkg, res, installing=False)

    def begin_uninstall_selected(self, targets):
        self.table_apps.icons.removing(True)
        worker = self.thread_uninstall_selected
        worker.targets = targets
        self._begin_action(self.i18n['batch.removing'], ACTION_UNINSTALL_SELECTED, worker=worker)
        self.comp_manager.set_components_visible(False)
        self._handle_console_option(True)
        self._enable_cancel_action(worker)
        worker.start()

    def _finish_uninstall_selected(self, result):
        self.table_apps.icons.removing(False, result.get('removed'))
        self._finish_action(ACTION_UNINSTALL_SELECTED, result=result)
        if result['types']:
            self._write_operation_logs('uninstall')
            self._post_transaction_failed = not result['success']
            self.begin_refresh_packages(pkg_types=result['types'], after_transaction=True)
            self.update_custom_actions()
            notify_tray()
        elif not result.get('cancelled'):
            self._show_console_errors()

    def begin_launch_package(self, pkg: PackageView):
        self._begin_action(action_label=self.i18n['manage_window.status.running_app'].format(pkg.model.name),
                           action_id=ACTION_LAUNCH, worker=self.thread_launch, package=pkg)
        self._handle_console_option(True)
        self.comp_manager.disable_visible()
        self.thread_launch.pkg = pkg
        self.thread_launch.start()

    def _finish_launch_package(self, success: bool):
        self._finish_action(action_id=ACTION_LAUNCH, result=dict(success=success))
        if success:
            QTimer.singleShot(1500, self.table_apps.icons.check_windows)
        if not success:
            self._show_console_errors()

    def _can_notify_user(self):
        return bool(self.config['system']['notifications']) and (self.isHidden() or self.isMinimized())

    def _change_label_status(self, status: str):
        if not self._bulk_progress:
            self.label_status.setText(status)

    def _change_label_substatus(self, substatus: str):
        self.label_substatus.setText('<p>{}</p>'.format(substatus))
        self.label_substatus.setVisible(bool(substatus) and self.operation_progress.isVisible())

    def _show_sort_indicator(self):
        header = self.table_apps.horizontalHeader()
        header.setSortIndicatorShown(self._sort is not None)
        if self._sort is not None:
            header.setSortIndicator(self._sort.column, Qt.DescendingOrder if self._sort.descending else Qt.AscendingOrder)

    def _sort_by_column(self, section):
        if section not in FIELDS or not self.table_apps.isEnabled():
            # QHeaderView moves its indicator even for non-sortable sections.
            self._show_sort_indicator()
            return
        descending = self._sort is not None and self._sort.column == section and not self._sort.descending
        self._sort = PackageSort(PackageColumn(section), descending)
        if not any(self._queries):
            self._normal_sort = self._sort
            self._sort.save(qt_utils.window_settings())
        self._show_sort_indicator()
        self._reorder_matches()

    def _ordered(self, rows):
        self._metadata_sort.stop()
        self._order_dirty = False
        catalogue, name = self._queries
        return ordered_packages(rows, self._sort, name or catalogue)

    def _resort_metadata(self):
        if self.table_apps.isEnabled():
            self._reorder_matches(only_if_changed=True)

    def _reorder_matches(self, only_if_changed=False):
        ordered = self._ordered(self.matched_packages)
        if only_if_changed and all(a is b for a, b in zip(ordered, self.matched_packages)):
            return
        self.matched_packages = ordered
        if not only_if_changed:
            self.page_index = 0
        self._follow_active_package()
        self._render_page()

    def _follow_active_package(self):
        active = self.table_apps.active_package()
        if active is not None and self.display_limit > 0:
            for index, row in enumerate(self.matched_packages):
                if row.key == active.key:
                    self.page_index = index // self.display_limit
                    break

    def _update_table(self, selection: PackageSelection, name: str, follow_active: bool):
        queries = (self._catalogue_query if self.search_performed else '', name.strip())
        if self._queries != queries:
            if not any(self._queries):
                save_table_state(qt_utils.window_settings(), self.table_apps)
            self._queries = queries
            self._sort = None if any(queries) else self._normal_sort
            self._show_sort_indicator()
        self.table_apps.retain_active_package(chain(self.pkgs_available, self.pkgs_installed))
        self.matched_packages = self._ordered(selection.packages)
        self._page_update_check = selection.show_update_checks
        context = (queries[0], self._gen_filters()._replace(name=queries[1]))
        table = self.table_apps
        previous = table.scroll_anchor() if follow_active else None
        table.prepare_columns(self.matched_packages, context, self.display_limit)
        anchor = None
        if self._saved_table and not any(queries) and self.matched_packages:
            state, self._saved_table = self._saved_table, {}
            table.restore_column_preferences(state.get('widths'))
            active, anchor = restored_position(state, self.matched_packages)
            if active is not None:
                table.restore_active_package(self.matched_packages[active], state.get('column'))
            index = active if active is not None else anchor
            if index is not None and self.display_limit > 0:
                self.page_index = index // self.display_limit
        elif follow_active:
            if previous is not None:
                anchor = next((i for i, row in enumerate(self.matched_packages) if row.key == previous.key), None)
                if anchor is not None and self.display_limit > 0:
                    self.page_index = anchor // self.display_limit
            self._follow_active_package()
        top = self.matched_packages[anchor] if anchor is not None else None
        self._render_page(top)

        # Late metadata can move a result from another page into the current one.
        self.stop_notifying_package_states()
        if self.matched_packages:
            self.thread_notify_pkgs_ready.pkgs = self.matched_packages
            self.thread_notify_pkgs_ready.work = True
            self.thread_notify_pkgs_ready.start()

    def _change_page(self, step: int):
        self.page_index += step
        self._render_page()

    def _render_page(self, top=None):
        page = paginate_packages(self.matched_packages, self.page_index, self.display_limit)
        self.page_index = page.index
        self.pkgs = page.packages
        self.table_apps.update_packages(self.pkgs, update_check_enabled=self._page_update_check, page=page.index, top=top)
        self.inspector.render(force=True)
        self.pager.show()
        self.previous_page.setVisible(page.last_index > 0)
        self.next_page.setVisible(page.last_index > 0)
        self.previous_page.setEnabled(page.index > 0)
        self.next_page.setEnabled(page.index < page.last_index)
        label = self.i18n['pagination.range'].format(page.first_item, page.last_item, page.total) if page.total else '0'
        self.label_displayed.setText(label)

    def update_bt_upgrade(self, installed_only: bool = True):
        show_bt_upgrade = not self.search_performed and installed_only and any(
            not pkg.model.is_update_ignored() and pkg.update_checked for pkg in self.matched_packages)
        self.comp_manager.set_component_visible(BT_UPGRADE, show_bt_upgrade)

    def _update_updates_filter(self, pkgs_info: dict, keep_selected: bool, ignore_updates: bool):
        available = pkgs_info['updates'] > 0 and pkgs_info['not_installed'] == 0
        self.comp_manager.set_component_visible(CHECK_UPDATES, available)

        if not available or ignore_updates:
            self._set_filter_checkbox(self.check_updates, False, 'filter_updates')
        elif not keep_selected:
            self._set_filter_checkbox(self.check_updates, True, 'filter_updates')

        if pkgs_info['napp_updates'] > 0 and self.filter_only_apps and not keep_selected:
            self._set_filter_checkbox(self.check_apps, False, 'filter_only_apps')

    def _set_filter_checkbox(self, checkbox: QCheckBox, checked: bool, attr: str):
        was_blocked = checkbox.blockSignals(True)
        checkbox.setChecked(checked)
        setattr(self, attr, checked)
        checkbox.blockSignals(was_blocked)

    def _gen_filters(self, ignore_updates: bool = False) -> PackageFilters:
        return PackageFilters(name=self.input_name.text(),
                              only_apps=False if self.search_performed else self.filter_only_apps,
                              only_verified=self.filter_only_verified,
                              only_updates=False if ignore_updates else self.filter_updates,
                              only_installed=self.filter_installed,
                              type=self.type_filter)

    def _open_inventory(self, backend: str, updates: bool):
        if self._snapshot is not None or not self.inspector.isEnabled():
            return
        self.stop_notifying_package_states()
        self.search_bar.clear()
        self.search_performed = False
        self.comp_manager.set_group_visible(GROUP_VIEW_INSTALLED, True)
        self.update_pkgs(None, as_installed=True, shortcut=(backend, updates))
        self._update_installed_button()

    def update_pkgs(self, new_pkgs: Optional[List[SoftwarePackage]], as_installed: bool,
                    types: Optional[Set[type]] = None, ignore_updates: bool = False,
                    keep_filters: bool = False, shortcut: Optional[Tuple[str, bool]] = None):
        self._hide_snapshot()
        if not self._settings_refresh:
            self.input_name.set_text('')
        if new_pkgs is None:
            packages = self.pkgs_installed
        else:
            packages = [PackageView(pkg, self.i18n, self._excluded_updates) for pkg in new_pkgs]
            if as_installed:
                packages = merge_installed_packages(self.pkgs_installed, packages, types)
                if self._excluded_updates:
                    installed_keys = {pkg.key for pkg in packages if pkg.model.installed}
                    missing_keys = self._excluded_updates - installed_keys
                    self._excluded_updates.difference_update(key for key in missing_keys
                                                             if not types or key.model_type in types)

        pkgs_info = summarize_packages(packages)
        keep_selected = keep_filters and bool(select_packages(
            packages, self._gen_filters(ignore_updates=ignore_updates)).packages)

        if not keep_filters:
            has_apps = pkgs_info['apps_count'] > 0
            self.check_apps.setCheckable(has_apps)
            self._set_filter_checkbox(self.check_apps, has_apps, 'filter_only_apps')

        self._update_verified_filter(verified_available=pkgs_info['verified'] > 0, keep_state=keep_filters)
        self._update_updates_filter(pkgs_info, keep_selected, ignore_updates)
        if shortcut:
            self.type_filter, updates = shortcut
            self.check_apps.setCheckable(True)
            self._set_filter_checkbox(self.check_apps, not updates, 'filter_only_apps')
            self._set_filter_checkbox(self.check_updates, updates, 'filter_updates')
            if updates:
                self.comp_manager.set_component_visible(CHECK_UPDATES, True)
        self._update_type_filters(keep_selected=keep_selected or bool(shortcut))
        self._update_installed_filter(installed_available=pkgs_info['installed'] > 0,
                                      keep_state=keep_filters,
                                      hide=as_installed)

        self.pkgs_available = list(packages)
        if as_installed:
            self.pkgs_installed = self.pkgs_available
            self.table_apps.icons.inventory(self.pkgs_installed)
            self.inspector.summary.recount(self.pkgs_installed)

        if not keep_filters:
            self.page_index = 0
        selection = select_packages(packages, self._gen_filters())
        self._update_table(selection, self.input_name.text(), follow_active=as_installed and new_pkgs is not None)
        self.update_bt_upgrade(selection.installed_only)

        if not self.installed_loaded and as_installed and not shortcut:
            self.installed_loaded = True

    def _update_installed_filter(self, keep_state: bool = True, hide: bool = False, installed_available: Optional[bool] = None):
        if installed_available is not None:
            has_installed = installed_available
        elif self.pkgs_available == self.pkgs_installed:  # it means the "installed" view is loaded
            has_installed = False
        else:
            has_installed = False
            if self.pkgs_available:
                for p in self.pkgs_available:
                    if p.model.installed:
                        has_installed = True
                        break

        if not keep_state or not has_installed:
            self._set_filter_checkbox(self.check_installed, False, 'filter_installed')

        if hide:
            self.comp_manager.set_component_visible(CHECK_INSTALLED, False)
        else:
            self.comp_manager.set_component_visible(CHECK_INSTALLED, has_installed)

    def _update_verified_filter(self, keep_state: bool = True, verified_available: Optional[bool] = None):
        if verified_available is not None:
            has_verified = verified_available
        else:
            has_verified = False
            if self.pkgs_available:
                has_verified = next((True for p in self.pkgs_available if p.model.is_trustable()), False)

        if not keep_state or not has_verified:
            self._set_filter_checkbox(self.check_verified, False, 'filter_only_verified')

        self.comp_manager.set_component_visible(CHECK_VERIFIED, has_verified)

    def _update_type_filters(self, keep_selected: bool = False):
        summary = self.inspector.summary
        if self.search_performed and self._search_types is not None:
            available = self._search_types.intersection(summary.enabled)
        else:
            available = (name for name in summary.enabled if summary.states.get(name) != InventoryState.UNAVAILABLE)
        available_types = {name: {'label': NAMES[name], 'icon': ''} for name in available}
        if not keep_selected or self.type_filter not in available_types:
            self.type_filter = ALL_PACKAGE_TYPES
        self.type_navigator.set_types(available_types, self.type_filter)
        self.type_navigator.setEnabled(True)
        self.comp_manager.set_component_visible(TYPE_NAVIGATOR, True)

    def upgrade_selected(self):
        self._start_upgrade(self.matched_packages)

    def upgrade_package(self, pkg: PackageView):
        self._start_upgrade([pkg], explicit_package=True)

    def _start_upgrade(self, packages, explicit_package=False):
        self.thread_update.prepare_packages(packages, explicit_package)
        self._begin_action(action_label=self.i18n['manage_window.status.upgrading'],
                           action_id=ACTION_UPGRADE, worker=self.thread_update)
        self.comp_manager.set_components_visible(False)
        self._handle_console_option(True)
        self.thread_update.start()
        self._enable_cancel_action(self.thread_update)

    def _finish_upgrade_selected(self, res: dict):
        self._finish_action(ACTION_UPGRADE, result=res)

        if res.get('id'):
            self._write_operation_logs('upgrade', custom_log_file=f"{self.thread_update.UPGRADE_LOGS_DIR}/{res['id']}.log")
            sum_log_file = self.thread_update.SUMMARY_FILE.format(res['id'])
            summ_msg = '* ' + self.i18n['console.upgrade_summary'].format(path=f'"{sum_log_file}"')
            self.textarea_details.appendPlainText(summ_msg)

        if res['types']:
            self._post_transaction_failed = not res['success']
            self.thread_refresh.upgraded = res.get('upgraded', {})
            self.begin_refresh_packages(pkg_types=res['types'], after_transaction=True)
            notify_tray()

        if res['success']:
            if self._can_notify_user():
                util.notify_user(self.i18n['notification.update_selected.success'].format(count=res['updated']))
        else:
            if not res['types']:
                self._show_console_errors()

            if not res.get('cancelled') and not res.get('unknown') and self._can_notify_user():
                util.notify_user(self.i18n['notification.update_selected.failed'])

        self.update_custom_actions()

    def _show_console_errors(self):
        if self.textarea_details.toPlainText():
            self.check_details.setChecked(True)
        else:
            self._handle_console_option(False)
            self.comp_manager.set_component_visible(CHECK_DETAILS, False)

    def _update_action_output(self, output: str):
        self.textarea_details.appendPlainText(output)

    def _record_result(self, result):
        queue = result.get('queue')
        unknown = result.get('unknown') or result.get('error') == 'operation.outcome_unknown'
        changed = result.get('installed') or result.get('removed')
        if (queue and 0 < queue.succeeded < queue.total) or (changed and not result['success']):
            outcome = 'partial'
        elif self._stop_requested == 'operation.stop_observing' and result.get('cancelled'):
            outcome = 'observation_stopped'
        elif unknown or (queue and queue.unknown):
            outcome = 'unknown'
        elif queue and queue.failed:
            outcome = 'failed'
        elif result.get('cancelled') or (queue and queue.cancelled):
            outcome = 'cancelled'
        elif not result['success']:
            outcome = 'failed'
        elif queue and queue.skipped:
            outcome = 'skipped'
        else:
            outcome = 'success'
        text = self.i18n['operation.result.' + outcome]
        if queue:
            text += f' · {queue.succeeded}/{queue.total}'
        elif self._action_label:
            text += ' · ' + self._action_label
        self._operation_result = text, outcome
        self._update_action_output(text)
        self.comp_manager.set_component_visible(CHECK_DETAILS, True)
        if queue is not None:
            self._update_action_output(self.operation_progress.queue_text(queue, final=True))

    def _begin_action(self, action_label: str, action_id: int = None, worker=None, package=None):
        self._operation_notice = None
        self._action_label = action_label
        self._bulk_progress = False
        self._progress_run = object()
        self._progress_sequence = 0
        label = package.model.name if package else ''
        if worker is not None:
            worker.prepare_progress(self._progress_run, label or action_label)
            self._stop_requested = None
            self._operation_result = None
            self._set_stop_button(None)
        self.operation_progress.begin(label or action_label)

        if action_id is not None:
            self.comp_manager.save_states(action_id, only_visible=True)

        # Hiding the toolbars can temporarily enlarge the viewport and clamp
        # the scrollbars, even when the table model stays untouched.
        if action_id in (ACTION_UPGRADE, ACTION_CUSTOM_ACTION, ACTION_UNINSTALL_SELECTED):
            self._action_scroll = [(bar, bar.value()) for bar in
                                   (self.table_apps.verticalScrollBar(), self.table_apps.horizontalScrollBar())]
        self._set_table_enabled(False)
        if action_id != ACTION_REFRESH:
            self.comp_manager.set_component_visible(SEARCH_BAR, False)
        self._change_status(action_label)

    def _set_lower_buttons_visible(self, visible: bool):
        self.comp_manager.set_group_visible(GROUP_LOWER_BTS, visible)

        if visible:
            self.comp_manager.set_component_visible(BT_CUSTOM_ACTIONS, bool(self.custom_actions))

    def _enable_cancel_action(self, action: AsyncAction, label_key='operation.cancel'):
        self._cancellable_action = action
        self._cancel_label_key = label_key
        self._set_stop_button(label_key)

    def _cancel_package_action(self):
        if self._cancellable_action and self.bt_cancel_action.isEnabled():
            self._stop_requested = self._stop_key
            self._cancellable_action.requestInterruption()
            self.bt_cancel_action.setText(self.i18n['operation.stop_requested'])
            self.bt_cancel_action.setEnabled(False)

    def _finish_action(self, action_id: int = None, result=None):
        self._operation_notice = None
        self._progress_run = None
        self._bulk_progress = False
        self.operation_progress.hide()
        self._cancellable_action = None
        self.bt_cancel_action.hide()

        if action_id is not None:
            self.comp_manager.restore_state(action_id)

        self.comp_manager.set_component_visible(SEARCH_BAR, True)
        if result is not None:
            self._record_result(result)
        self._change_status()
        self._change_label_substatus('')
        self._set_table_enabled(True)
        if self._plan_scroll:
            self.table_container.parentWidget().layout().activate()
            self.table_apps.updateGeometries()
            for bar, value in self._plan_scroll:
                bar.setValue(value)
        self._action_scroll = self._plan_scroll = None

    def begin_downgrade(self, pkg: PackageView):
        pwd, proceed = self._ask_root_password(SoftwareAction.DOWNGRADE, pkg)

        if not proceed:
            return

        self.table_apps.stop_file_downloader()
        label = f"{self.i18n['manage_window.status.downgrading']} {pkg.model.name}"
        self._begin_action(action_label=label, action_id=ACTION_DOWNGRADE, worker=self.thread_downgrade, package=pkg)
        self.comp_manager.set_components_visible(False)
        self._handle_console_option(True)

        self.thread_downgrade.pkg = pkg
        self.thread_downgrade.root_pwd = pwd
        if label_key := package_cancel_label(pkg.model):
            self._enable_cancel_action(self.thread_downgrade, label_key)
        self.thread_downgrade.start()

    def _finish_downgrade(self, res: dict):
        self._finish_action(ACTION_DOWNGRADE, result=res)
        self._write_operation_logs('downgrade', res['app'])

        if res['success']:

            if self._can_notify_user():
                util.notify_user('{} {}'.format(res['app'], self.i18n['downgraded']))

            self._post_transaction_failed = False
            self.begin_refresh_packages(pkg_types={res['app'].model.__class__} if len(self.pkgs) > 1 else None)
            self._show_console_checkbox_if_output()
            self.update_custom_actions()
            notify_tray()
        else:
            self._show_console_errors()
            if not res.get('cancelled') and not res.get('unknown'):

                if not res.get('cancelled') and not res.get('unknown') and self._can_notify_user():
                    util.notify_user(self.i18n['notification.downgrade.failed'])

    def begin_show_info(self, pkg: dict):
        self._begin_action(self.i18n['manage_window.status.info'], action_id=ACTION_INFO)
        self.comp_manager.disable_visible()

        self.thread_show_info.pkg = pkg
        self.thread_show_info.start()

    def _finish_show_info(self, pkg_info: dict):
        self._finish_action(action_id=ACTION_INFO)

        if pkg_info:
            if len(pkg_info) > 1:
                dialog_info = InfoDialog(pkg_info=pkg_info, icon_cache=self.icon_cache, i18n=self.i18n,
                                         can_open_url=self.can_open_urls)
                dialog_info.exec_()
            else:
                dialog.show_message(title=self.i18n['warning'].capitalize(),
                                    body=self.i18n['manage_window.info.no_info'].format(bold(pkg_info['__app__'].model.name)),
                                    type_=MessageType.WARNING)

    def begin_show_screenshots(self, pkg: PackageView):
        self._begin_action(action_label=self.i18n['manage_window.status.screenshots'].format(bold(pkg.model.name)),
                           action_id=ACTION_SCREENSHOTS)
        self.comp_manager.disable_visible()

        self.thread_screenshots.pkg = pkg
        self.thread_screenshots.start()

    def _finish_show_screenshots(self, res: dict):
        self._finish_action(ACTION_SCREENSHOTS)

        if res.get('screenshots'):
            diag = ScreenshotsDialog(pkg=res['pkg'],
                                     http_client=self.http_client,
                                     icon_cache=self.icon_cache,
                                     logger=self.logger,
                                     i18n=self.i18n,
                                     screenshots=res['screenshots'])
            diag.exec_()
        else:
            dialog.show_message(title=self.i18n['error'],
                                body=self.i18n['popup.screenshots.no_screenshot.body'].format(bold(res['pkg'].model.name)),
                                type_=MessageType.ERROR)

    def begin_show_history(self, pkg: PackageView):
        self._begin_action(self.i18n['manage_window.status.history'], action_id=ACTION_HISTORY)
        self.comp_manager.disable_visible()

        self.thread_show_history.pkg = pkg
        self.thread_show_history.start()

    def _finish_show_history(self, res: dict):
        self._finish_action(ACTION_HISTORY)

        if res.get('error'):
            self._handle_console_option(True)
            self.textarea_details.appendPlainText(res['error'])
            self.check_details.setChecked(True)
        elif not res['history'].history:
            dialog.show_message(title=self.i18n['action.history.no_history.title'],
                                body=self.i18n['action.history.no_history.body'].format(bold(res['history'].pkg.name)),
                                type_=MessageType.WARNING)
        else:
            dialog_history = HistoryDialog(res['history'], self.icon_cache, self.i18n)
            dialog_history.exec_()

    def search(self):
        word = self._catalogue_query if self._settings_refresh else self.search_bar.text().strip()
        if not word and self.search_performed:
            self._begin_loading_installed()
        elif word:
            self.table_apps.stop_file_downloader()
            self._handle_console_option(False)
            self._operation_result = None
            self.filter_updates = False
            if not self._settings_refresh:
                self.filter_installed = False
            label = f"{self.i18n['manage_window.status.searching']} {word if word else ''}"
            self._begin_action(action_label=label, action_id=ACTION_SEARCH)
            self.comp_manager.set_components_visible(False)
            self.thread_search.word = word
            self.thread_search.start()

    def _finish_search(self, res: dict):
        self._finish_action()
        if not res['error']:
            self.search_performed = True
            self._catalogue_query = res['query']
            self._search_types = {BACKENDS[cls] for cls in self.manager.get_managed_types() if cls in BACKENDS}
            self.comp_manager.set_group_visible(GROUP_VIEW_SEARCH, True)
            self.update_pkgs(res['pkgs_found'], as_installed=False, ignore_updates=True,
                             keep_filters=self._settings_refresh)
            self._set_lower_buttons_visible(True)
            self._update_installed_button()
            self._hide_filters_no_packages()
        else:
            self.comp_manager.restore_state(ACTION_SEARCH)
            if self._settings_refresh:
                self.update_pkgs([row.model for row in self.pkgs_available], as_installed=False,
                                 keep_filters=True, ignore_updates=True)
            dialog.show_message(title=self.i18n['warning'].capitalize(), body=self.i18n[res['error']], type_=MessageType.WARNING)

        self._settings_refresh = False
        self._resume_navigation()

    def _ask_root_password(self, action: SoftwareAction, pkg: PackageView) -> Tuple[Optional[str], bool]:
        pwd = None
        requires_root = self.manager.requires_root(action, pkg.model)

        if not user.is_root() and requires_root:
            valid, pwd = RootDialog.ask_password(self.context, i18n=self.i18n, comp_manager=self.comp_manager)
            if not valid:
                return pwd, False

        return pwd, True

    def install(self, pkg: PackageView):
        pwd, proceed = self._ask_root_password(SoftwareAction.INSTALL, pkg)

        if not proceed:
            return

        self._begin_action('{} {}'.format(self.i18n['manage_window.status.installing'], pkg.model.name),
                           action_id=ACTION_INSTALL, worker=self.thread_install, package=pkg)
        self.comp_manager.set_groups_visible(False, GROUP_UPPER_BAR, GROUP_LOWER_BTS)
        self._handle_console_option(True)

        self.thread_install.pkg = pkg
        self.thread_install.root_pwd = pwd
        if label_key := package_cancel_label(pkg.model):
            self._enable_cancel_action(self.thread_install, label_key)
        self.thread_install.start()

    def _write_operation_logs(self, type_: str, pkg: Optional[PackageView] = None,
                              custom_log_file: Optional[str] = None):

        console_output = self.textarea_details.toPlainText()

        if console_output:
            if custom_log_file:
                log_dir = os.path.dirname(custom_log_file)
                log_file = custom_log_file
            else:
                log_dir = f"{get_profile().logs_dir}/{type_}"
                if pkg:
                    log_dir = f"{log_dir}/{pkg.model.get_type()}/{pkg.model.name}"

                log_file = f'{log_dir}/{int(time.time())}.log'

            try:
                Path(log_dir).mkdir(parents=True, exist_ok=True)
            except OSError:
                self.logger.error(f"Could not create the operation log directory '{log_dir}'")
                return

            try:
                with open(log_file, 'w+') as f:
                    f.write(console_output)
            except OSError:
                self.logger.error(f"Could not write the operation log to file '{log_file}'")
                return

            log_msg = '\n* ' + self.i18n['console.operation_log'].format(path=f'"{log_file}"')
            self.textarea_details.appendPlainText(log_msg)

    def _finish_installation_change(self, pkg: PackageView, res: dict, *, installing: bool):
        installed, removed = res.get('installed') or [], res.get('removed') or []
        success = res['success']
        self.update_custom_actions()

        if not success:
            self._show_console_errors()
            if not res.get('cancelled') and not res.get('unknown') and self._can_notify_user():
                action = 'install' if installing else 'uninstall'
                util.notify_user('{}: {}'.format(pkg.model.name, self.i18n[f'notification.{action}.failed']))

        if not (success or installed or removed):
            return

        self.stop_notifying_package_states()
        for model in chain(installed, removed):
            self.inspector.summary.states[model.get_type()] = InventoryState.UNCHECKED
        self.pkgs_installed = apply_installed_changes(self.pkgs_installed, installed, removed, self.i18n,
                                                      self._excluded_updates)
        if self.search_performed:
            old_key = pkg.key
            self.pkgs_available = apply_search_changes(self.pkgs_available, pkg if success else None,
                                                       installed, removed)
            self.table_apps.replace_active_package_key(old_key, pkg.key)
        else:
            self.pkgs_available = self.pkgs_installed

        self.inspector.summary.recount(self.pkgs_installed)
        self.table_apps.icons.inventory(self.pkgs_installed)
        if not installing or not success:
            notify_tray()

        if pkg.model.get_type() == 'flatpak':
            if self.search_performed:
                self.installed_loaded = False
            else:
                self._post_transaction_failed = not success
                self.begin_refresh_packages(pkg_types={type(pkg.model)})
                return

        if not installing and success:
            self._show_console_checkbox_if_output()
        self._update_installed_filter(installed_available=any(row.model.installed for row in self.pkgs_available),
                                      hide=not self.search_performed)
        self.begin_apply_filters(keep_page=True)

    def _finish_install(self, res: dict):
        self._finish_action(action_id=ACTION_INSTALL, result=res)
        pkg = res['pkg']
        self._write_operation_logs('install', pkg)
        if res['success'] and self._can_notify_user():
            model = res['installed'][0] if res['installed'] else pkg.model
            util.notify_user('{} ({}) {}'.format(model.name, model.get_type(), self.i18n['installed']))

        self._finish_installation_change(pkg, res, installing=True)

    def begin_execute_custom_action(self, pkg: Optional[PackageView], action: CustomSoftwareAction):
        if isinstance(self.current_page, SettingsPage) and not self.leave_page(
                lambda: self.begin_execute_custom_action(pkg, action)):
            return False
        if pkg is None and action.requires_confirmation and \
                not ConfirmationDialog(title=self.i18n['confirmation'].capitalize(),
                                       body='<p>{}</p>'.format(self.i18n['custom_action.proceed_with'].capitalize().format(bold(self.i18n[action.i18n_label_key]))),
                                       icon=QIcon(action.icon_path) if action.icon_path else self.icon_app,
                                       i18n=self.i18n).ask():
            return False

        pwd = None

        if not user.is_root() and action.requires_root:
            valid, pwd = RootDialog.ask_password(self.context, i18n=self.i18n, comp_manager=self.comp_manager)

            if not valid:
                return

        if not self.leave_page():
            return False
        action_label = self.i18n[action.i18n_status_key]

        if pkg:
            if '{}' in action_label:
                action_label = action_label.format(pkg.model.name)
            else:
                action_label += f' {pkg.model.name}'

        if action.refresh:
            self.table_apps.stop_file_downloader()

        self._begin_action(action_label=action_label, action_id=ACTION_CUSTOM_ACTION,
                           worker=self.thread_custom_action, package=pkg)
        self.comp_manager.set_components_visible(False)
        self._handle_console_option(True)

        self.thread_custom_action.pkg = pkg
        self.thread_custom_action.root_pwd = pwd
        self.thread_custom_action.custom_action = action
        self.thread_custom_action.start()
        if action.cancellable:
            label = 'operation.stop_observing' if action.manager_method == 'observe_refreshes' else 'operation.cancel'
            self._enable_cancel_action(self.thread_custom_action, label)

    def _finish_execute_custom_action(self, res: dict):
        if not res['success'] and res.get('error'):
            self._log_diagnostic(self.i18n[res['error']])
        self._finish_action(ACTION_CUSTOM_ACTION, result=res)

        queue = res.get('queue')
        attempted = (res.get('removed') or res.get('installed')
                     or queue and (queue.succeeded or queue.failed or queue.cancelled or queue.unknown))
        refreshing = res['action'].refresh and (res['success'] or attempted)
        if refreshing:
            self._post_transaction_failed = not res['success']
            self.update_custom_actions()
            self.thread_refresh.upgraded = res.get('upgraded', {})
            self.begin_refresh_packages(pkg_types={type(res['pkg'].model)} if res['pkg'] else None,
                                        after_transaction=True)
            if res['pkg'] or attempted:
                notify_tray()
        else:
            if res['success']:
                self._show_console_checkbox_if_output()
            else:
                self._show_console_errors()

    def _show_console_checkbox_if_output(self):
        if self.textarea_details.toPlainText():
            self.comp_manager.set_component_visible(CHECK_DETAILS, True)
        else:
            self.comp_manager.set_component_visible(CHECK_DETAILS, False)

    def _open_applications(self):
        if self.current_page is None:
            self._begin_loading_installed()
        elif not self.leave_page():
            self.installed_button.setChecked(False)

    def show_icon_picker(self, row, dropped=None):
        if (self.current_page is None and self.table_apps.isEnabled()
                and self.table_apps.model().row_for(row) >= 0 and icon_key(row.model)):
            self.open_page(IconPickerPage, row, dropped)

    def open_page(self, page_type, *args):
        if self._progress_run is not None or self._upgrade_confirmation is not None:
            return
        if isinstance(self.current_page, page_type) or not self.leave_page(lambda: self.open_page(page_type, *args)):
            return
        page = page_type(self, *args)
        table = self.table_apps
        self._page_scroll = [(bar, bar.value()) for bar in
                             (table.verticalScrollBar(), table.horizontalScrollBar())]
        self._page_controls = [(control, control.isEnabled()) for control in
                               (self.type_navigator, self.operation_area, self.installed_button)]
        self.current_page = page
        for control, _ in self._page_controls:
            control.setEnabled(control is self.installed_button)
        self.installed_button.setChecked(False)
        self.workspace.hide()
        self.layout().addWidget(page, 0, 1)
        page.show()
        page.setFocus()

    def leave_page(self, after_save=None):
        page = self.current_page
        if page is None:
            return True
        if not page.can_leave(after_save):
            return False
        self.current_page = None
        self.layout().removeWidget(page)
        page.hide()
        page.deleteLater()
        for control, enabled in self._page_controls:
            control.setEnabled(enabled)
        self.installed_button.setChecked(not self.search_performed)
        self.workspace.show()
        self.layout().activate()
        self.table_apps.setFocus()
        for bar, value in self._page_scroll:
            bar.setValue(value)
        return True

    def show_settings(self):
        self.open_page(SettingsPage)

    def show_backend_actions(self):
        if self._progress_run is None and not isinstance(self.current_page, BackendActionsPage):
            self.update_custom_actions()
            self.open_page(BackendActionsPage)

    def begin_ignore_updates(self, pkg: PackageView):
        status_key = 'ignore_updates' if not pkg.model.is_update_ignored() else 'ignore_updates_reverse'
        self._begin_action(action_label=self.i18n['manage_window.status.{}'.format(status_key)].format(pkg.model.name),
                           action_id=ACTION_IGNORE_UPDATES, worker=self.thread_ignore_updates, package=pkg)
        self._handle_console_option(True)
        self.comp_manager.disable_visible()
        self.thread_ignore_updates.pkg = pkg
        self.thread_ignore_updates.start()

    def finish_ignore_updates(self, res: dict):
        outcome = 'success' if res['success'] else 'fail'
        message = self.i18n[f"action.{res['action']}.{outcome}"].format(res['pkg'].model.name)
        self._update_action_output(message)
        self._finish_action(action_id=ACTION_IGNORE_UPDATES, result=res)

        if res['success']:
            source = res['pkg']
            for row in chain(self.pkgs_available, self.pkgs_installed):
                if row.key == source.key:
                    row.update_model(source.model)

            self.inspector.summary.recount(self.pkgs_installed)
            self.begin_apply_filters(keep_page=True)
            notify_tray()
        else:
            self._show_console_errors()

    def _resume_navigation(self):
        callback, self._after_refresh = self._after_refresh, None
        if callback:
            callback()

    def reload(self, after_refresh=None):
        self._after_refresh = after_refresh
        self.update_custom_actions()
        self.verify_warnings()
        # A partial refresh retains failed inventories. Never retain rows of disabled managers.
        self.inspector.summary.configure(self.manager)
        available = self.manager.get_managed_types()
        self.pkgs_installed = [row for row in self.pkgs_installed if type(row.model) in available]
        self._settings_refresh = True
        if self.search_performed and available:
            self.pkgs_available = [row for row in self.pkgs_available if type(row.model) in available]
            self.installed_loaded = False
            self.search()
        else:
            self.begin_refresh_packages()

    def closeEvent(self, event: QCloseEvent) -> None:
        if not self.leave_page(self.close):
            event.ignore()
            return
        if self._upgrade_confirmation is not None:
            self._upgrade_confirmation.answered.emit(False)
            event.ignore()
            return
        if self._cancellable_action:
            self._cancel_package_action()
            event.ignore()
            return
        # needs to be stopped to avoid a Qt exception/crash
        self.table_apps.stop_file_downloader(wait=True)
        if not any(self._queries):
            save_table_state(qt_utils.window_settings(), self.table_apps)
        qt_utils.save_window_geometry(self)

    @property
    def can_open_urls(self) -> bool:
        if self._can_open_urls is None:
            self._can_open_urls = shutil.which("xdg-open")

        return self._can_open_urls
