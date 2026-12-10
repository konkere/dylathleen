import os
import re
import sys
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta
from html import escape
from io import StringIO
from logging import Logger
from pathlib import Path
from queue import Queue
from typing import List, Type, Set, Tuple, Optional, Pattern

import requests
from PyQt5.QtCore import QThread, pyqtSignal, QObject
from PyQt5.QtGui import QIcon
from PyQt5.QtWidgets import QWidget

from dylathleen.api import user
from dylathleen.api.abstract.cache import MemoryCache
from dylathleen.api.abstract.controller import SoftwareManager, UpgradeRequirement, UpgradeRequirements, SoftwareAction
from dylathleen.api.abstract.handler import ProcessWatcher
from dylathleen.api.abstract.model import PackageStatus, SoftwarePackage, CustomSoftwareAction
from dylathleen.api.abstract.view import MessageType, MultipleSelectComponent, InputOption, TextComponent, \
    FormComponent, ViewComponent
from dylathleen.api.exception import NoInternetException, OperationOutcomeUnknown
from dylathleen.api.progress import OperationQueue, Outcome, Phase, Progress, ProgressEvent, package_key
from dylathleen.commons.internet import InternetChecker
from dylathleen.commons.regex import RE_URL
from dylathleen.commons.system import ProcessHandler, SimpleProcess
from dylathleen.commons.view_utils import get_human_size_str
from dylathleen.daemon.client import AuthorizationDenied, UpgradeCancelled
from dylathleen.view.core.config import CoreConfigManager
from dylathleen.view.core.profile import get_profile
from dylathleen.view.qt import commons
from dylathleen.view.qt.commons import sort_packages, PackageFilters
from dylathleen.view.qt.qt_utils import get_current_screen_geometry
from dylathleen.view.qt.view_index import query_packages
from dylathleen.view.qt.view_model import PackageView, PackageViewStatus
from dylathleen.view.util.translation import I18n

RE_VERSION_IN_NAME = re.compile(r'\s+version\s+[\w.]+\s*$')


class AsyncAction(QThread, ProcessWatcher):

    signal_output = pyqtSignal(str)  # print messages to the terminal widget
    signal_confirmation = pyqtSignal(dict)  # asks the users to confirm something
    signal_finished = pyqtSignal(object)  # informs the main window that the action has finished
    signal_message = pyqtSignal(dict)  # asks the GUI to show an error popup
    signal_status = pyqtSignal(str)  # changes the GUI status message
    signal_substatus = pyqtSignal(str)  # changes the GUI substatus message
    signal_operation_progress = pyqtSignal(object)
    signal_root_password = pyqtSignal()

    def __init__(self, i18n: I18n, root_password: Optional[Tuple[bool, str]] = None):
        super(AsyncAction, self).__init__()
        self.i18n = i18n
        self.wait_confirmation = False
        self.confirmation_res = None
        self.root_password = root_password
        self.stop = False
        self.prepare_progress(None)

    def prepare_progress(self, run, label=''):
        self._progress_run = run
        self._progress_label = label
        self._current_progress = Progress(Phase.PREPARING, label=label)
        self._operation_queue = None
        self._last_progress = None
        self._progress_sequence = 0

    def _emit_progress(self):
        state = self._current_progress, self.queue_progress()
        if self._progress_run is not None and state != self._last_progress:
            self._last_progress = state
            self._progress_sequence += 1
            self.signal_operation_progress.emit(ProgressEvent(self._progress_run, *state, self._progress_sequence))

    def report_progress(self, progress):
        self._current_progress = replace(progress, label=progress.label or self._progress_label)
        self._emit_progress()

    def set_operation_queue(self, packages):
        self._operation_queue = OperationQueue(packages)
        self._emit_progress()

    def queue_progress(self):
        if self._operation_queue is not None:
            return self._operation_queue.snapshot()

    def begin_items(self, packages):
        packages = tuple(packages)
        if self._operation_queue is not None:
            self._operation_queue.active = packages
        self._progress_label = ', '.join(package.name for package in packages)
        self.report_progress(Progress(Phase.PREPARING))

    def finish_items(self, packages, outcome):
        if self._operation_queue is not None:
            self._operation_queue.finish(packages, outcome)
            self._emit_progress()

    def finish_active_items(self, outcome):
        if self._operation_queue is not None:
            self.finish_items(self._operation_queue.active, outcome)
            self._operation_queue.active = ()

    def request_confirmation(self, title: str, body: str, components: List[ViewComponent] = None,
                             confirmation_label: str = None, deny_label: str = None, deny_button: bool = True,
                             window_cancel: bool = False,
                             confirmation_button: bool = True,
                             min_width: Optional[int] = None,
                             min_height: Optional[int] = None,
                             max_width: Optional[int] = None, count_selected: bool = False,
                             scroll_content: bool = True) -> bool:
        previous = self._current_progress
        self.report_progress(Progress(Phase.CONFIRMING))
        self.wait_confirmation = True
        self.signal_confirmation.emit({'title': title, 'body': body, 'components': components,
                                       'confirmation_label': confirmation_label, 'deny_label': deny_label,
                                       'deny_button': deny_button, 'window_cancel': window_cancel,
                                       'confirmation_button': confirmation_button, 'min_width': min_width,
                                       'min_height': min_height, 'max_width': max_width, 'count_selected': count_selected,
                                       'scroll_content': scroll_content})
        self.wait_user()
        self.report_progress(previous)
        return self.confirmation_res

    def request_root_password(self) -> Tuple[bool, Optional[str]]:
        previous = self._current_progress
        self.report_progress(Progress(Phase.AUTHORIZING))
        self.wait_confirmation = True
        self.signal_root_password.emit()
        self.wait_user()
        self.report_progress(previous)
        res = self.root_password
        self.root_password = None
        return res

    def confirm(self, res: bool):
        self.confirmation_res = res
        self.wait_confirmation = False

    def set_root_password(self, valid: bool, password: str):
        self.root_password = (valid, password)
        self.wait_confirmation = False

    def wait_user(self):
        while self.wait_confirmation:
            self.msleep(10)

    def print(self, msg: str):
        if msg:
            self.signal_output.emit(msg)

    def show_message(self, title: str, body: str, type_: MessageType = MessageType.INFO):
        self.signal_message.emit({'title': title, 'body': body, 'type': type_})

    def notify_finished(self, res: object = None):
        self.signal_finished.emit(res)

    def change_status(self, status: str):
        if status:
            self.signal_status.emit(status)

    def change_substatus(self, substatus: str):
        self.signal_substatus.emit(substatus)

    def should_stop(self):
        return self.stop or self.isInterruptionRequested()

    def request_reboot(self, msg: str) -> bool:
        if self.request_confirmation(title=self.i18n['action.request_reboot.title'],
                                     body=msg,
                                     confirmation_label=self.i18n['yes'].capitalize(),
                                     deny_label=self.i18n['bt.not_now']):
            ProcessHandler(self).handle_simple(SimpleProcess(['reboot']))
            return True

        return False


class UpgradeSelected(AsyncAction):

    def __init__(self, manager: SoftwareManager, internet_checker: InternetChecker, i18n: I18n,
                 parent_widget: QWidget, pkgs: List[PackageView] = None):
        super(UpgradeSelected, self).__init__(i18n=i18n)
        self.UPGRADE_LOGS_DIR = str(get_profile().logs_dir / 'upgrade')
        self.SUMMARY_FILE = self.UPGRADE_LOGS_DIR + '/{}_summary.txt'
        self.pkgs = pkgs
        self.manager = manager
        self.internet_checker = internet_checker
        self._parent_widget = parent_widget
        self.explicit_package = False

    def _req_as_option(self, req: UpgradeRequirement, tooltip: bool = True, custom_tooltip: str = None, required_size: bool = True, display_sizes: bool = True,
                       positive_size_symbol: bool = False) -> InputOption:
        if req.pkg.installed:
            icon_path = req.pkg.get_disk_icon_path()

            if not icon_path:
                icon_path = req.pkg.get_type_icon_path()
            elif not os.path.isfile(icon_path) or QIcon.fromTheme(icon_path).isNull():
                icon_path = req.pkg.get_type_icon_path()

        else:
            icon_path = req.pkg.get_type_icon_path()

        size_str = None
        if display_sizes:
            fields = []
            if req.extra_size is not None or not required_size:
                storage_size = get_human_size_str(req.extra_size, positive_size_symbol) or self.i18n['action.update.size_unknown']
                fields.append(f"{self.i18n['action.update.storage_size']}: {storage_size}")
            if required_size:
                fields.append(f"{self.i18n['action.update.download_size']}: {self._download_label([req])}")
            size_str = ' | '.join(fields)

        label = f"{req.pkg.name} {f' ({req.pkg.latest_version})' if req.pkg.latest_version else ''}"

        if req.pkg.update:
            preview = req.pkg.update_version_label(self.i18n)
            if preview:
                label = f"{req.pkg.name} ({preview})"

        if size_str:
            label += f' | {size_str}'

        return InputOption(label=label,
                           value=None,
                           tooltip=custom_tooltip if custom_tooltip else (req.pkg.get_name_tooltip() if tooltip else None),
                           read_only=True,
                           icon_path=icon_path)

    def _download_label(self, reqs: List[UpgradeRequirement]) -> str:
        known = [req for req in reqs if req.required_size is not None]
        if not known:
            return self.i18n['action.update.size_unknown']
        upper = any(req.download_is_upper_bound for req in known)
        size = get_human_size_str(sum(req.required_size for req in known), round_up=upper)
        label = f'≤ {size}' if upper else size
        if len(known) < len(reqs):
            return self.i18n['action.update.partial_download'].format(size=label, known=len(known), total=len(reqs))
        return label

    def _storage_label(self, reqs: List[UpgradeRequirement], removing: bool = False) -> str:
        if any(req.extra_size is None for req in reqs):
            return self.i18n['action.update.size_unknown']
        size = sum(req.extra_size for req in reqs)
        return get_human_size_str(-size if removing else size, positive_sign=not removing)

    def _gen_cannot_upgrade_form(self, reqs: List[UpgradeRequirement]) -> FormComponent:
        reqs.sort(key=UpgradeRequirement.sort_by_priority)
        opts = [self._req_as_option(req=r, tooltip=False, custom_tooltip=r.reason, display_sizes=False) for r in reqs]
        comps = [MultipleSelectComponent(label='', options=opts, default_options=set(opts))]

        return FormComponent(label='{} ({}: {})'.format(self.i18n['action.update.cannot_update_label'],
                                                        self.i18n['amount'].capitalize(), len(opts)),
                             components=comps)

    def _download_form(self, reqs: List[UpgradeRequirement], title: str, tooltip: bool = False) -> FormComponent:
        opts = [self._req_as_option(req, tooltip=tooltip, custom_tooltip=req.reason, positive_size_symbol=True)
                for req in reqs]
        comps = [MultipleSelectComponent(label='', options=opts, default_options=set(opts))]
        label = (f"{self.i18n[title].capitalize()} ({self.i18n['amount'].capitalize()}: {len(opts)} | "
                 f"{self.i18n['action.update.storage_size']}: {self._storage_label(reqs)} | "
                 f"{self.i18n['action.update.download_size']}: {self._download_label(reqs)})")
        return FormComponent(label=label, components=comps)

    def _gen_to_remove_form(self, reqs: List[UpgradeRequirement]) -> FormComponent:
        opts = [self._req_as_option(r, False, r.reason, required_size=False) for r in reqs]
        comps = [MultipleSelectComponent(label='', options=opts, default_options=set(opts))]

        lb = '{} ({}: {} | {}: {})'.format(self.i18n['action.update.label_to_remove'].capitalize(),
                                           self.i18n['amount'].capitalize(),
                                           len(opts),
                                           self.i18n['action.update.storage_size'],
                                           self._storage_label(reqs, removing=True))
        return FormComponent(label=lb, components=comps)

    def _request_password(self) -> Tuple[bool, Optional[str]]:
        if not user.is_root():
            success, pwd = self.request_root_password()

            if not success:
                return False, None

            return True, pwd

        return True, None

    def _trim_disk(self, root_password: Optional[str]):
        self.change_status('{}...'.format(self.i18n['action.disk_trim'].capitalize()))
        self.change_substatus('')

        success, output = ProcessHandler(self).handle_simple(SimpleProcess(['fstrim', '/', '-v'], root_password=root_password))

        if not success:
            self.show_message(title=self.i18n['success'].capitalize(),
                              body=self.i18n['action.disk_trim.error'],
                              type_=MessageType.ERROR)

    def _write_summary_log(self, upgrade_id: str, requirements: UpgradeRequirements):
        try:
            Path(self.UPGRADE_LOGS_DIR).mkdir(parents=True, exist_ok=True)

            summary_text = StringIO()
            summary_text.write('Upgrade summary ( id: {} )'.format(upgrade_id))

            if requirements.cannot_upgrade:
                summary_text.write('\nCannot upgrade:')

                for dep in requirements.cannot_upgrade:
                    type_label = self.i18n.get('gem.{}.type.{}.label'.format(dep.pkg.gem_name, dep.pkg.get_type().lower()), dep.pkg.get_type().capitalize())
                    summary_text.write('\n * Type:{}\tName: {}\tVersion: {}\tReason: {}'.format(type_label, dep.pkg.name, dep.pkg.version if dep.pkg.version else '?', dep.reason if dep.reason else '?'))

                summary_text.write('\n')

            if requirements.to_remove:
                summary_text.write('\nMust be removed:')

                for dep in requirements.to_remove:
                    type_label = self.i18n.get('gem.{}.type.{}.label'.format(dep.pkg.gem_name, dep.pkg.get_type().lower()), dep.pkg.get_type().capitalize())
                    summary_text.write('\n * Type:{}\tName: {}\tVersion: {}\tReason: {}'.format(type_label, dep.pkg.name, dep.pkg.version if dep.pkg.version else '?', dep.reason if dep.reason else '?'))

                summary_text.write('\n')

            if requirements.to_install:
                summary_text.write('\nMust be installed:')

                for dep in requirements.to_install:
                    type_label = self.i18n.get(
                        'gem.{}.type.{}.label'.format(dep.pkg.gem_name, dep.pkg.get_type().lower()),
                        dep.pkg.get_type().capitalize())
                    summary_text.write('\n * Type:{}\tName: {}\tVersion: {}\tReason: {}'.format(type_label,
                                                                                                dep.pkg.name,
                                                                                                dep.pkg.version if dep.pkg.version else '?',
                                                                                                dep.reason if dep.reason else '?'))

                summary_text.write('\n')

            if requirements.to_upgrade:
                summary_text.write('\nWill be upgraded:')

                for dep in requirements.to_upgrade:
                    type_label = self.i18n.get('gem.{}.type.{}.label'.format(dep.pkg.gem_name, dep.pkg.get_type().lower()), dep.pkg.get_type().capitalize())
                    summary_text.write(
                        '\n * Type:{}\tName: {}\tVersion:{} \tNew version: {}'.format(type_label,
                                                                                      dep.pkg.name,
                                                                                      dep.pkg.version if dep.pkg.version else '?',
                                                                                      dep.pkg.latest_version if dep.pkg.latest_version else '?'))

                summary_text.write('\n')

            summary_text.seek(0)

            with open(self.SUMMARY_FILE.format(upgrade_id), 'w+') as f:
                f.write(summary_text.read())

        except Exception:
            traceback.print_exc()

    def run(self):
        result = {'success': False, 'updated': 0, 'types': set(), 'id': None, 'cancelled': False}
        try:
            self._run_upgrade(result)
        except AuthorizationDenied as error:
            result['cancelled'] = True
            self.print(str(error))
        except UpgradeCancelled:
            result['cancelled'] = True
        except Exception:
            self.manager.logger.exception('Package upgrade failed')
            self.print(self.i18n['operation.unexpected_error'])
        finally:
            self.pkgs = None
            self.explicit_package = False
            self.root_password = None
            queue = self.queue_progress()
            if queue is not None:
                result['queue'] = queue
                result['updated'] = queue.succeeded
                if queue.unknown:
                    result['unknown'] = True
            self.notify_finished(result)

    def _run_upgrade(self, result):
        if self.should_stop():
            raise UpgradeCancelled()
        if not self.internet_checker.is_available():
            self.print(self.i18n['internet.required'])
            return

        root_user = user.is_root()
        to_update = [pkg for pkg in self.pkgs if pkg.model.can_be_updated()
                     and not pkg.model.is_update_ignored() and (pkg.update_checked or self.explicit_package)]

        if not to_update:
            return

        models = list({package_key(view.model): view.model for view in to_update}.values())
        if len(models) == 1:
            self.begin_items(models)

        self.change_substatus(self.i18n['action.update.requirements.status'])
        requirements = self.manager.get_upgrade_requirements(models, None, self)

        if self.should_stop():
            raise UpgradeCancelled()
        if not requirements:
            return

        comps = []
        if requirements.cannot_upgrade:
            comps.append(self._gen_cannot_upgrade_form(requirements.cannot_upgrade))

        if requirements.to_install:
            comps.append(self._download_form(requirements.to_install, 'action.update.required_label', tooltip=True))

        if requirements.to_remove:
            comps.append(self._gen_to_remove_form(requirements.to_remove))

        can_upgrade = bool(requirements.to_upgrade)
        if can_upgrade:
            comps.append(self._download_form(requirements.to_upgrade, 'action.update.label_to_upgrade'))

        if requirements.related_downloads:
            comps.append(self._download_form(requirements.related_downloads, 'action.update.related_downloads'))

        downloads = (requirements.to_install or []) + (requirements.to_upgrade or []) + requirements.related_downloads
        disc_size_text = f"{self.i18n['action.update.total_storage_size']}: {self._storage_label(downloads)}"
        download_size_text = f"{self.i18n['action.update.download_size']}: {self._download_label(downloads)}"

        comps.insert(0, TextComponent(f'{disc_size_text} ({download_size_text})', size=14, word_wrap=True))
        comps.insert(1, TextComponent(''))

        if self.manager.system_upgrade_targets(requirements).get('deb-get'):
            comps.append(TextComponent(self.i18n['action.update.debget_scope'], word_wrap=True))

        app_config = CoreConfigManager().get_config()
        trim_setting = app_config['disk']['trim']['after_upgrade']
        trim_choice = None
        if trim_setting is None:
            trim_choice = MultipleSelectComponent(None, [InputOption(self.i18n['action.trim_disk.ask'], True)])
            comps.append(trim_choice)

        screen_width = get_current_screen_geometry(self._parent_widget).width()
        if not self.request_confirmation(title=self.i18n['action.update.summary'].capitalize(), body='', components=comps,
                                         confirmation_label=self.i18n['proceed'].capitalize(), deny_label=self.i18n['cancel'].capitalize(),
                                         confirmation_button=can_upgrade, min_width=int(0.45 * screen_width)):
            raise UpgradeCancelled()

        if self.should_stop():
            raise UpgradeCancelled()
        if not can_upgrade:
            return

        targets = [req.pkg for req in requirements.to_upgrade]
        blocked = [req.pkg for req in requirements.cannot_upgrade or ()]
        self.set_operation_queue((*targets, *blocked))
        executable = set(map(package_key, targets))
        self.finish_items((pkg for pkg in blocked if package_key(pkg) not in executable), Outcome.SKIPPED)

        if not self.internet_checker.is_available():
            self.print(self.i18n['internet.required'])
            return

        should_trim = bool(trim_choice.get_selected_values()) if trim_choice else bool(trim_setting)
        root_password = None
        if not root_user and (should_trim or any(self.manager.requires_root(SoftwareAction.UPGRADE, req.pkg)
                                                 for req in requirements.to_upgrade)):
            valid_password, root_password = self._request_password()

            if not valid_password:
                raise UpgradeCancelled()

        self.change_substatus('')

        timestamp = datetime.now()
        upgrade_id = 'upgrade_{}{}{}_{}'.format(timestamp.year, timestamp.month, timestamp.day, int(time.time()))
        result['id'] = upgrade_id

        self._write_summary_log(upgrade_id, requirements)

        try:
            result['success'] = bool(self.manager.upgrade(requirements, root_password, self))
        finally:
            result['types'] = requirements.attempted_types
            if requirements.outcome_unknown:
                result['unknown'] = True
            self.change_substatus('')

        if result['success']:
            if should_trim and not self.should_stop():
                self._trim_disk(root_password)

            if app_config['updates']['ask_for_reboot'] and not self.should_stop():
                msg = '<p>{}</p>{}</p><br/><p>{}</p>'.format(self.i18n['action.update.success.reboot.line1'],
                                                             self.i18n['action.update.success.reboot.line2'],
                                                             self.i18n['action.update.success.reboot.line3'])
                self.request_reboot(msg)


class RefreshApps(AsyncAction):

    def __init__(self, i18n: I18n, manager: SoftwareManager, pkg_types: Set[Type[SoftwarePackage]] = None):
        super(RefreshApps, self).__init__(i18n=i18n)
        self.manager = manager
        self.pkg_types = pkg_types
        self.after_transaction = False

    def run(self):
        try:
            res = self.manager.read_installed(pkg_types=self.pkg_types, disk_loader=None, only_apps=False,
                                              internet_available=True, limit=-1, after_transaction=self.after_transaction)
            refreshed_types = set()

            if res:
                for idx, ins in enumerate(res.installed):
                    if self.pkg_types:
                        refreshed_types.add(ins.__class__)

            elif self.pkg_types:
                refreshed_types = self.pkg_types

            self.notify_finished({'installed': res.installed, 'total': res.total, 'types': refreshed_types})
        except Exception:
            traceback.print_exc()
            self.notify_finished({'installed': [], 'total': 0, 'types': set()})
        finally:
            self.pkg_types = None
            self.after_transaction = False


class UninstallPackage(AsyncAction):

    def __init__(self, manager: SoftwareManager, icon_cache: MemoryCache, i18n: I18n, pkg: PackageView = None):
        super(UninstallPackage, self).__init__(i18n=i18n)
        self.pkg = pkg
        self.manager = manager
        self.icon_cache = icon_cache
        self.root_pwd = None

    def run(self):
        if self.pkg:
            try:
                res = self.manager.uninstall(self.pkg.model, self.root_pwd, self, None)

                if res.success and res.removed:
                    for p in res.removed:
                        if p.icon_url:
                            self.icon_cache.delete(p.icon_url)

                        self.manager.clean_cache_for(p)

                self.notify_finished({'success': res.success, 'removed': res.removed, 'pkg': self.pkg})
            except UpgradeCancelled:
                self.notify_finished({'success': False, 'removed': None, 'pkg': self.pkg, 'cancelled': True})
            except OperationOutcomeUnknown:
                self.print(self.i18n['operation.outcome_unknown'])
                self.notify_finished({'success': False, 'removed': None, 'pkg': self.pkg, 'unknown': True})
            except Exception:
                traceback.print_exc()
                self.notify_finished({'success': False, 'removed': None, 'pkg': self.pkg})
            finally:
                self.pkg = None
                self.root_pwd = None


class DowngradePackage(AsyncAction):

    def __init__(self, manager: SoftwareManager, i18n: I18n, pkg: PackageView = None):
        super(DowngradePackage, self).__init__(i18n=i18n)
        self.manager = manager
        self.pkg = pkg
        self.root_pwd = None

    def run(self):
        if self.pkg:
            success = cancelled = unknown = False
            self.confirmation_res = None
            try:
                success = self.manager.downgrade(self.pkg.model, self.root_pwd, self)
            except UpgradeCancelled:
                cancelled = True
            except OperationOutcomeUnknown:
                unknown = True
                self.print(self.i18n['operation.outcome_unknown'])
            except (requests.exceptions.ConnectionError, NoInternetException):
                success = False
                self.print(self.i18n['internet.required'])
            finally:
                self.notify_finished({'app': self.pkg, 'success': success,
                                      'cancelled': cancelled or (not success and (self.should_stop() or self.confirmation_res is False)),
                                      'unknown': unknown})
                self.pkg = None
                self.root_pwd = None


class ShowPackageInfo(AsyncAction):

    def __init__(self, i18n: I18n, manager: SoftwareManager, pkg: PackageView = None):
        super(ShowPackageInfo, self).__init__(i18n=i18n)
        self.pkg = pkg
        self.manager = manager

    def run(self):
        if self.pkg:
            info = {'__app__': self.pkg}

            pkg_info = self.manager.get_info(self.pkg.model)

            if pkg_info:
                info.update(pkg_info)

            self.notify_finished(info)
            self.pkg = None


class ShowPackageHistory(AsyncAction):

    def __init__(self, manager: SoftwareManager, i18n: I18n, pkg: PackageView = None):
        super(ShowPackageHistory, self).__init__(i18n=i18n)
        self.pkg = pkg
        self.manager = manager

    def run(self):
        if self.pkg:
            try:
                self.notify_finished({'history': self.manager.get_history(self.pkg.model)})
            except (requests.exceptions.ConnectionError, NoInternetException) as e:
                self.notify_finished({'error': self.i18n['internet.required']})
            finally:
                self.pkg = None


class SearchPackages(AsyncAction):

    def __init__(self, i18n: I18n, manager: SoftwareManager):
        super(SearchPackages, self).__init__(i18n=i18n)
        self.word = None
        self.manager = manager

    def run(self):
        search_res = {'pkgs_found': [], 'error': None}

        if self.word:
            try:
                res = self.manager.search(words=self.word, disk_loader=None, limit=-1)
                search_res['pkgs_found'] = sort_packages((*(res.installed or ()), *(res.new or ())), self.word)
            except NoInternetException:
                search_res['error'] = 'internet.required'
            finally:
                self.notify_finished(search_res)
                self.word = None


class InstallPackage(AsyncAction):

    def __init__(self, manager: SoftwareManager, icon_cache: MemoryCache, i18n: I18n, pkg: PackageView = None):
        super(InstallPackage, self).__init__(i18n=i18n)
        self.pkg = pkg
        self.manager = manager
        self.icon_cache = icon_cache
        self.root_pwd = None

    def run(self):
        if self.pkg:
            res = {'success': False, 'installed': None, 'removed': None, 'pkg': self.pkg}

            try:
                transaction_res = self.manager.install(self.pkg.model, self.root_pwd, None, self)
                res['success'] = transaction_res.success
                res['installed'] = transaction_res.installed
                res['removed'] = transaction_res.removed

                if transaction_res.success and transaction_res.installed:
                    primary = transaction_res.installed[0]
                    if primary.supports_disk_cache():
                        icon_data = self.icon_cache.get(primary.icon_url)
                        self.manager.cache_to_disk(pkg=primary,
                                                   icon_bytes=icon_data.get('bytes') if icon_data else None,
                                                   only_icon=False)
            except UpgradeCancelled:
                res['cancelled'] = True
            except OperationOutcomeUnknown:
                res['unknown'] = True
                self.print(self.i18n['operation.outcome_unknown'])
            except (requests.exceptions.ConnectionError, NoInternetException):
                res['success'] = False
                self.print(self.i18n['internet.required'])
            finally:
                if not res['success'] and self.should_stop():
                    res['cancelled'] = True
                self.signal_finished.emit(res)
                self.pkg = None
                self.root_pwd = None


class AnimateProgress(QThread):

    signal_change = pyqtSignal(int)

    def __init__(self):
        super(AnimateProgress, self).__init__()
        self.progress_value = 0
        self.increment = 5
        self.stop = False
        self.limit = 100
        self.wait_time = 50
        self.last_progress = 0
        self.manual = False
        self.paused = False

    def _reset(self):
        self.progress_value = 0
        self.increment = 5
        self.stop = False
        self.limit = 100
        self.wait_time = 50
        self.last_progress = 0
        self.manual = False
        self.paused = False

    def set_progress(self, val: int):
        if 0 <= val <= 100:
            self.limit = val
            self.manual = True
            self.increment = 0.5
            self.paused = False

            if self.progress_value >= val:
                self.progress_value = val

    def pause(self):
        self.paused = True

    def animate(self):
        self.paused = False

    def run(self):

        current_increment = self.increment

        while not self.stop:
            if not self.paused:
                if self.progress_value != self.last_progress:
                    self.signal_change.emit(self.progress_value)
                    self.last_progress = self.progress_value

                if not self.manual:
                    if self.progress_value >= self.limit:
                        current_increment = -self.increment
                    elif self.progress_value <= 0:
                        current_increment = self.increment
                else:
                    if self.progress_value >= self.limit:
                        current_increment = 0
                    else:
                        current_increment = self.increment

                self.progress_value += current_increment

            super(AnimateProgress, self).msleep(self.wait_time)

        self.signal_change.emit(100)
        self._reset()


class NotifyPackagesReady(QThread):

    signal_finished = pyqtSignal()
    signal_changed = pyqtSignal(object)

    def __init__(self, pkgs: List[PackageView] = None):
        super(NotifyPackagesReady, self).__init__()
        self.pkgs = pkgs
        self.work = True

    def run(self):
        timeout = datetime.now() + timedelta(seconds=15)

        to_verify = {p.table_index: p for p in self.pkgs}
        while self.work and datetime.now() < timeout:
            to_remove = []
            for idx, pkg in to_verify.items():
                if not self.work:
                    break
                elif pkg.model.status == PackageStatus.READY:
                    to_remove.append(idx)
                    if pkg.status == PackageViewStatus.LOADING:
                        self.signal_changed.emit(pkg)

            if not self.work:
                break

            if datetime.now() >= timeout:
                break

            for idx in to_remove:
                del to_verify[idx]

            if not to_verify:
                break

            self.msleep(100)

        self.pkgs = None
        self.work = True
        self.signal_finished.emit()

    def stop_working(self):
        self.work = False


class NotifyInstalledLoaded(QThread):
    signal_loaded = pyqtSignal()

    def __init__(self):
        super(NotifyInstalledLoaded, self).__init__()
        self.loaded = False

    def notify_loaded(self):
        self.loaded = True

    def run(self):
        self.msleep(100)
        self.signal_loaded.emit()


class ListWarnings(QThread):

    signal_warnings = pyqtSignal(list)

    def __init__(self, man: SoftwareManager, i18n: I18n):
        super(QThread, self).__init__()
        self.i18n = i18n
        self.man = man

    def run(self):
        warnings = self.man.list_warnings(internet_available=True)
        if warnings:
            self.signal_warnings.emit(warnings)


class LaunchPackage(AsyncAction):

    def __init__(self, i18n: I18n, manager: SoftwareManager, pkg: PackageView = None):
        super(LaunchPackage, self).__init__(i18n=i18n)
        self.pkg = pkg
        self.manager = manager

    def run(self):
        try:
            self.manager.launch(self.pkg.model)
        except Exception as error:
            self.show_message(self.i18n['error'].capitalize(), escape(str(error)), MessageType.ERROR)
            self.notify_finished(False)
        else:
            self.notify_finished(True)


class ApplyFilters(AsyncAction):

    signal_table = pyqtSignal(list)

    def __init__(self, i18n: I18n, logger: Logger, filters: Optional[PackageFilters] = None,
                 pkgs: Optional[List[PackageView]] = None, index: Optional[dict] = None):
        super(ApplyFilters, self).__init__(i18n=i18n)
        self.logger = logger
        self.index = index
        self.filters = filters
        self.pkgs = pkgs
        self.wait_table_update = False

    def stop_waiting(self):
        self.wait_table_update = False

    def run(self):
        if self.filters is not None:
            if self.filters.anything or not self.pkgs:
                sorted_pkgs = self.pkgs or []
            else:
                ti = time.time()
                sort_term = (self.filters.name or self.filters.search or "").lower()  # improves displayed matches when no name typed
                matched_pkgs = query_packages(index=self.index, filters=self.filters)
                sorted_pkgs = commons.sort_packages(pkgs=matched_pkgs, word=sort_term)
                tf = time.time()
                self.logger.info(f"Took {tf - ti:.9f} seconds to filter and sort packages")

            self.wait_table_update = True
            self.signal_table.emit(sorted_pkgs)

            while self.wait_table_update:
                super(ApplyFilters, self).msleep(1)

        self.notify_finished()


class CustomAction(AsyncAction):

    def __init__(self, manager: SoftwareManager, i18n: I18n, custom_action: CustomSoftwareAction = None, pkg: PackageView = None, root_password: Optional[str] = None):
        super(CustomAction, self).__init__(i18n=i18n)
        self.manager = manager
        self.pkg = pkg
        self.custom_action = custom_action
        self.root_pwd = root_password

    def run(self):
        res = {'success': False, 'pkg': self.pkg, 'action': self.custom_action, 'error': None, 'error_type': MessageType.ERROR}
        try:
            res['success'] = self.manager.execute_custom_action(action=self.custom_action,
                                                                pkg=self.pkg.model if self.pkg else None,
                                                                root_password=self.root_pwd,
                                                                watcher=self)
        except UpgradeCancelled:
            res['cancelled'] = True
        except OperationOutcomeUnknown:
            res['error'] = 'operation.outcome_unknown'
            res['error_type'] = MessageType.WARNING
        except (requests.exceptions.ConnectionError, NoInternetException):
            res['success'] = False
            res['error'] = 'internet.required'
            res['error_type'] = MessageType.WARNING
            self.signal_output.emit(self.i18n['internet.required'])
        except Exception:
            self.manager.logger.exception('Custom package action failed')
            res['error'] = 'operation.unexpected_error'
            self.print(self.i18n[res['error']])
        finally:
            self.pkg = None
            self.custom_action = None
            self.root_pwd = None
            queue = self.queue_progress()
            if queue is not None:
                res['queue'] = queue
            self.notify_finished(res)


class ShowScreenshots(AsyncAction):

    def __init__(self, i18n: I18n, manager: SoftwareManager, pkg: PackageView = None):
        super(ShowScreenshots, self).__init__(i18n=i18n)
        self.pkg = pkg
        self.manager = manager

    def run(self):
        if self.pkg:
            self.notify_finished({'pkg': self.pkg, 'screenshots': tuple(self.manager.get_screenshots(self.pkg.model))})

        self.pkg = None


class IgnorePackageUpdates(AsyncAction):

    def __init__(self, i18n: I18n, manager: SoftwareManager, pkg: PackageView = None):
        super(IgnorePackageUpdates, self).__init__(i18n=i18n)
        self.pkg = pkg
        self.manager = manager

    def run(self):
        if self.pkg:
            ignored = self.pkg.model.is_update_ignored()
            action = 'ignore_updates_reverse' if ignored else 'ignore_updates'
            res = {'action': action, 'success': False, 'pkg': self.pkg}
            try:
                if ignored:
                    self.manager.revert_ignored_update(self.pkg.model)
                else:
                    self.manager.ignore_update(self.pkg.model)
                res['success'] = self.pkg.model.is_update_ignored() != ignored
            except Exception:
                self.manager.logger.exception('Could not change update exclusion')
            finally:
                self.pkg = None
                self.notify_finished(res)


class SaveTheme(QThread):

    def __init__(self, theme_key: Optional[str], parent: Optional[QWidget] = None):
        super(SaveTheme, self).__init__(parent=parent)
        self.theme_key = theme_key

    def run(self):
        if self.theme_key:
            configman = CoreConfigManager()
            core_config = configman.get_config()
            core_config['ui']['theme'] = self.theme_key

            try:
                configman.save_config(core_config)
            except Exception:
                traceback.print_exc()


class StartAsyncAction(QThread):

    signal_start = pyqtSignal()

    def __init__(self, delay_in_milis: int = -1, parent: Optional[QObject] = None):
        super(StartAsyncAction, self).__init__(parent=parent)
        self.delay = delay_in_milis

    def run(self):
        if self.delay > 0:
            self.msleep(self.delay)

        self.signal_start.emit()


class URLFileDownloader(QThread):

    signal_downloaded = pyqtSignal(str, bytes, object)

    def __init__(self, logger: Logger, max_workers: int = 50, request_timeout: int = 30, inactivity_timeout: int = 3,
                 max_downloads: int = -1, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._logger = logger
        self._queue = Queue()
        self._max_workers = max_workers
        self._request_timeout = request_timeout
        self._inactivity_timeout = inactivity_timeout
        self._max_downloads = max_downloads
        self._stop = False

    def _get(self, url_: str, id_: Optional[object]):
        if self._stop:
            self._logger.info(f"File '{url_}' download cancelled")
            return

        try:
            res = requests.get(url=url_, timeout=self._request_timeout)
            content = res.content if res.status_code == 200 else None
            self.signal_downloaded.emit(url_, content, id_)
        except Exception as e:
            self._logger.error(f"[ERROR] could not download file from '{url_}': "
                               f"{e.__class__.__name__}({str(e.args)})\n")

    def run(self) -> None:
        download_count = 0
        futures = []
        with ThreadPoolExecutor(max_workers=self._max_workers) as executor:
            while not self._stop and (self._max_downloads <= 0 or download_count < self._max_downloads):
                try:
                    url_, id_ = self._queue.get(timeout=self._inactivity_timeout)
                    futures.append(executor.submit(self._get, url_, id_))
                    download_count += 1
                except Exception:
                    self._stop = True

            cancelled_count = 0
            for f in futures:
                if not f.done():
                    f.cancel()
                    cancelled_count += 1

            if cancelled_count > 0:
                self._logger.info(f"{cancelled_count} file downloads cancelled")

        self._logger.info(f"Finished to download files (count={download_count})")

    def stop(self) -> None:
        self._stop = True

    def get(self, url: str, id_: Optional[object]):
        final_url = url.strip() if url else None

        if final_url:
            if RE_URL.match(final_url):
                self._queue.put((final_url, id_))
            else:
                self.signal_downloaded.emit(final_url, None, id_)
