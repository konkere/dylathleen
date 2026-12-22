import fcntl
import re
import subprocess
import time
import traceback
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass, replace
from html import escape
from pathlib import Path
from typing import List, Set, Type, Optional, Tuple, Generator

import yaml

from dylathleen.api import user
from dylathleen.api.abstract.controller import SoftwareManager, InventoryState, SearchResult, ApplicationContext, UpgradeRequirements, \
    TransactionResult, SoftwareAction, SettingsView, SettingsController
from dylathleen.api.abstract.disk import DiskCacheLoader
from dylathleen.api.abstract.handler import ProcessWatcher, TaskManager
from dylathleen.api.abstract.model import CustomSoftwareAction, SoftwarePackage, PackageHistory, PackageUpdate, PackageStatus, UpdateIssue
from dylathleen.api.abstract.view import SingleSelectComponent, SelectViewType, InputOption, PanelComponent, FormComponent, MessageType, MultipleSelectComponent
from dylathleen.api.exception import OperationOutcomeUnknown
from dylathleen.api.progress import Outcome, Phase, Progress, StopMode
from dylathleen.commons.application_names import snap_title
from dylathleen.commons.boot import CreateConfigFile
from dylathleen.commons.config import save_yaml_atomically
from dylathleen.commons.app_launch import ApplicationLauncher, LaunchState
from dylathleen.commons.html import bold
from dylathleen.commons.system import ProcessHandler
from dylathleen.commons.view_utils import new_select, get_human_size_str
from dylathleen.daemon.client import UpgradeCancelled
from dylathleen.gems.snap import snap, get_icon_path, snapd
from dylathleen.gems.snap.cleanup import CleanupChanged, IncompleteInventory, read_snapshot
from dylathleen.gems.snap.config import SnapConfigManager
from dylathleen.gems.snap.model import SnapApplication
from dylathleen.gems.snap.snapd import ChangeNotFound, SnapdClient
from dylathleen.gems.snap.updates import SnapUpdateCache, revision

RE_AVAILABLE_CHANNELS = re.compile(r'^[ \t]*([a-z0-9][a-z0-9/.-]*)[ \t]+snap install[ \t]+--', re.MULTILINE)
CHANGE_POLL_INTERVAL = 0.5
RECONNECT_INTERVAL = 5


class StoreUnavailable(Exception):
    pass


class ChannelSelectionCancelled(Exception):
    pass


@dataclass(frozen=True)
class ChangeResult:
    success: bool
    output: str
    change_id: str | None

    def __bool__(self):
        return self.success


class SnapManager(SoftwareManager, SettingsController):

    def __init__(self, context: ApplicationContext):
        super(SnapManager, self).__init__(context=context)
        self.i18n = context.i18n
        self.enabled = True
        self.logger = context.logger
        self.ubuntu_distro = context.distro == 'ubuntu'
        self.info_path = None
        self.configman = SnapConfigManager()
        self.launcher = ApplicationLauncher(self.i18n)
        self.update_cache = SnapUpdateCache()

    def search(self, words: str, disk_loader: DiskCacheLoader, limit: int = -1) -> SearchResult:
        if not snap.is_installed() or not snapd.is_running():
            return SearchResult([], [], 0)

        snapd_client = SnapdClient(self.logger)
        apps_found = snapd_client.query(words)

        res = SearchResult([], [], 0)

        if apps_found:
            installed = self.read_installed(disk_loader=None).installed

            for app_json in apps_found:
                snap_id = app_json.get('id')
                matches = [pkg for pkg in installed if snap_id and pkg.id == snap_id]
                if matches:
                    res.installed.extend(matches)
                else:
                    res.new.append(self._map_to_app(app_json, installed=False))

        res.total = len(res.installed) + len(res.new)
        return res

    def read_installed(self, disk_loader: DiskCacheLoader, limit: int = -1, only_apps: bool = False, pkg_types: Set[Type[SoftwarePackage]] = None, internet_available: bool = None) -> SearchResult:
        if not snap.is_installed():
            return SearchResult([], None, 0, inventory_state=InventoryState.UNAVAILABLE)
        if not snapd.is_running():
            return SearchResult([], None, 0, inventory_state=InventoryState.FAILED)
        client = SnapdClient(self.logger)
        result = self._inventory(client, internet_available)
        if not result.installed:
            return result
        commands = defaultdict(list)
        for app in client.list_only_apps():
            commands[app['snap']].append(app)
        profiles = self.launcher.saved_profiles()
        try:
            links = read_snapshot(client).display_links()
        except IncompleteInventory:
            links = {}
        for pkg in result.installed:
            pkg.dependencies, pkg.dependents = links.get(pkg.name, (None, None))
            pkg.snap_commands = tuple(commands[pkg.name])
            choices = snap.launch_choices(pkg.name, pkg.id, pkg.snap_commands)
            pkg.app = bool(choices)
            pkg.application_title = snap_title(pkg, getattr(self.i18n, 'current_key', None))
            self.launcher.populate_commands(pkg, choices, pkg.name, profiles)
            if not choices and any(command.get('daemon') for command in pkg.snap_commands):
                pkg.launch_state = LaunchState(reason='snap.launch.services')
        return result

    def _inventory(self, client, online):
        rows = client.list_all_snaps()
        if getattr(client, 'inventory_failed', False) is True:
            return SearchResult([], None, 0, inventory_state=InventoryState.FAILED)
        updates, checked = self._updates(client, rows, online)
        ignored = self._ignored_updates()
        installed = []
        for row in rows:
            pkg = self._map_to_app(row, installed=True)
            if not pkg.id:
                pkg.update_issue = UpdateIssue.LOCAL_SNAP
            elif online and not checked:
                pkg.update_issue = UpdateIssue.ERROR
            pkg.updates_ignored = pkg.name in ignored
            available = updates.get((pkg.name, pkg.id))
            if available:
                pkg.update = True
                pkg.latest_version, pkg.target_revision = available
            installed.append(pkg)
        state = InventoryState.CHECKED if checked and online else InventoryState.UNCHECKED
        return SearchResult(installed, None, len(installed), inventory_state=state)

    def downgrade(self, pkg: SnapApplication, root_password: Optional[str], watcher: ProcessWatcher) -> bool:
        if not snap.is_installed():
            watcher.print("'snap' seems not to be installed")
            return False
        if not snapd.is_running():
            watcher.print("'snapd' seems not to be running")
            return False

        return bool(self._run_change((pkg.name,), watcher, verb='revert',
                                     command=lambda: snap.start_revert(pkg.name, root_password)))

    def upgrade(self, requirements: UpgradeRequirements, root_password: Optional[str], watcher: ProcessWatcher) -> bool:
        ignored = self._ignored_updates()
        selected = {req.pkg.name: req.pkg for req in requirements.to_upgrade or ()}
        targets = {name: pkg for name, pkg in selected.items()
                   if pkg.can_be_updated() and not pkg.is_update_ignored() and name not in ignored}
        for name in selected.keys() - targets.keys():
            watcher.print(self.i18n['snap.update.skipped'].format(name))
        watcher.finish_items((selected[name] for name in selected.keys() - targets.keys()), Outcome.SKIPPED)
        if not targets:
            return True

        watcher.begin_items(targets.values())
        result = self._refresh(tuple(targets), root_password, watcher)
        if not isinstance(result, ChangeResult):
            return bool(result)
        if result.success and result.change_id is None:
            watcher.finish_items(targets.values(), Outcome.SKIPPED)
            return True

        watcher.report_progress(Progress(Phase.FINALIZING))
        client = SnapdClient(self.logger)
        try:
            actual = {row['name']: revision(row.get('revision')) for row in client.list_all_snaps()}
        finally:
            client.session.close()
        verified = True
        for name, pkg in targets.items():
            current = actual.get(name)
            current_matches = current is not None and current == getattr(pkg, 'target_revision', None)
            changed = current is not None and current != getattr(pkg, 'rev', None)
            if current_matches or (result.success and changed):
                outcome = Outcome.SUCCESS if changed else Outcome.SKIPPED
            elif not result.success and len(targets) == 1:
                outcome = Outcome.FAILED
            else:
                outcome = Outcome.UNKNOWN
                watcher.print(self.i18n['snap.update.unverified'].format(name))
                verified = False
            watcher.finish_items((pkg,), outcome)
        return bool(result) and verified

    def read_installed_after_transaction(self, disk_loader, internet_available):
        return self.read_installed(disk_loader, internet_available=False)

    def _ignored_updates(self):
        return set(self.configman.get_config()['ignored_updates'])

    def _set_ignored(self, pkg, ignore):
        config = self.configman.get_config()
        ignored = set(config['ignored_updates'])
        if ignore:
            ignored.add(pkg.name)
        else:
            ignored.discard(pkg.name)
        config['ignored_updates'] = sorted(ignored)
        self.configman.save_config(config)
        pkg.updates_ignored = ignore

    def ignore_update(self, pkg):
        self._set_ignored(pkg, True)

    def revert_ignored_update(self, pkg):
        self._set_ignored(pkg, False)

    def _refresh_journal_path(self):
        return Path(self.configman.file_path).with_name('snap-refreshes.yml')

    @staticmethod
    def _read_refresh_journal(path):
        try:
            pending = yaml.safe_load(path.read_text())
        except FileNotFoundError:
            return {}
        if not isinstance(pending, dict):
            raise ValueError('Invalid Snap refresh journal')
        return {key: record for key, record in pending.items()
                if isinstance(key, str) and key.isascii() and key.isdecimal()
                and isinstance(record, dict) and isinstance(record.get('names'), list)
                and all(isinstance(name, str) for name in record['names'])}

    @contextmanager
    def _refresh_journal(self):
        path = self._refresh_journal_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.with_suffix('.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield path, self._read_refresh_journal(path)

    def gen_custom_actions(self):
        yield CustomSoftwareAction('snap.cleanup.title', 'snap.cleanup.status', get_icon_path(), 'clean_unused',
                                   i18n_description_key='snap.cleanup.description', requires_root=False,
                                   requires_confirmation=False, refresh=True, cancellable=True)
        try:
            pending = self._read_refresh_journal(self._refresh_journal_path())
        except (OSError, ValueError, yaml.YAMLError):
            return
        if pending:
            key = 'snap.update.observe'
            yield CustomSoftwareAction(key, key, get_icon_path(), 'observe_refreshes', requires_root=False,
                                       requires_confirmation=False, cancellable=True)

    def observe_refreshes(self, root_password, watcher):
        try:
            pending = self._read_refresh_journal(self._refresh_journal_path())
        except (OSError, ValueError, yaml.YAMLError) as error:
            self.logger.warning('Could not read the Snap refresh journal: %s', error)
            raise OperationOutcomeUnknown() from None
        client = SnapdClient(self.logger)
        success = True
        try:
            for change_id, record in pending.items():
                watcher.print(self.i18n['snap.update.resuming'].format(change_id))
                success = self._observe_refresh(client, change_id, ', '.join(record['names']), watcher,
                                                record.get('verb', 'refresh')) and success
        finally:
            client.session.close()
        return success

    def _forget_refresh(self, change_id):
        try:
            with self._refresh_journal() as (path, pending):
                if change_id in pending:
                    del pending[change_id]
                    save_yaml_atomically(path, pending)
        except (OSError, ValueError, yaml.YAMLError) as error:
            self.logger.warning('Could not clear Snap change %s: %s', change_id, error)

    def _submit_change(self, client, names, watcher, channel, verb, command, verify=None):
        with self._refresh_journal() as (path, pending):
            for change_id, record in pending.items():
                if set(names).intersection(record['names']):
                    if verify is not None:
                        raise CleanupChanged()
                    watcher.print(self.i18n['snap.update.resuming'].format(change_id))
                    return True, change_id, record, ''

            for name in names:
                if watcher.should_stop():
                    raise UpgradeCancelled()
                ongoing = client.active_changes(name)
                if ongoing is None:
                    watcher.print(self.i18n['snap.update.cannot_check'].format(name))
                    raise OperationOutcomeUnknown()
                if ongoing:
                    change_id = ongoing[0].get('id') if isinstance(ongoing[0], dict) else None
                    watcher.print(self.i18n['snap.update.already_running'].format(name, change_id or '—'))
                    raise OperationOutcomeUnknown()

            if verify is not None:
                verify()
            if watcher.should_stop():
                raise UpgradeCancelled()
            watcher.report_progress(Progress(Phase.APPLYING, ', '.join(names), stop_mode=StopMode.OBSERVATION))
            handler = ProcessHandler(watcher)
            try:
                started, output = handler.handle_simple(command(), timeout=45)
            except subprocess.TimeoutExpired:
                watcher.print(self.i18n['snap.update.submission_unknown'])
                raise OperationOutcomeUnknown() from None
            except OSError as error:
                self.logger.warning('Could not start Snap %s: %s', verb, error)
                watcher.print(self.i18n['snap.update.start_failed'].format(', '.join(names)))
                return False, None, None, ''
            change_id = next((line for line in map(str.strip, output.splitlines())
                              if line.isascii() and line.isdecimal()), None)
            if change_id is not None:
                record = {'names': list(names), 'channel': channel, 'verb': verb}
                pending[change_id] = record
                try:
                    save_yaml_atomically(path, pending)
                except OSError as error:
                    self.logger.warning('Could not save Snap change %s: %s', change_id, error)
                return started, change_id, record, output
            if not started and any(client.active_changes(name) != [] for name in names):
                watcher.print(self.i18n['snap.update.submission_unknown'])
                raise OperationOutcomeUnknown()
            return started, None, None, output

    def _refresh(self, names, root_password, watcher, channel=None):
        return self._run_change(names, watcher, channel, verb='refresh',
                                command=lambda: snap.start_refresh(names, root_password, channel))

    def _run_change(self, names, watcher, channel=None, *, verb, command, verify=None):
        client = SnapdClient(self.logger)
        try:
            try:
                started, change_id, record, output = self._submit_change(client, names, watcher, channel, verb, command,
                                                                         verify)
            except (OSError, ValueError, yaml.YAMLError) as error:
                self.logger.warning('Could not read the Snap refresh journal: %s', error)
                watcher.print(self.i18n['snap.update.cannot_check'].format(', '.join(names)))
                raise OperationOutcomeUnknown() from None
            if change_id is None:
                return ChangeResult(started, output, None)
            previous_verb = record.get('verb', 'refresh')
            result = self._observe_refresh(client, change_id, ', '.join(record['names']), watcher, previous_verb)
            if set(names) != set(record['names']) or channel != record.get('channel') or verb != previous_verb:
                watcher.print(self.i18n['snap.update.selection_not_started'].format(change_id))
                raise OperationOutcomeUnknown()
            return ChangeResult(result, output, change_id)
        finally:
            client.session.close()

    def _observe_refresh(self, client, change_id, label, watcher, verb='refresh'):
        disconnected = False
        last_stage = None
        logged_monitors = set()
        sample = None
        prefix = 'snap.update' if verb == 'refresh' else 'snap.operation'
        watcher.report_progress(Progress(Phase.WAITING, label, stop_mode=StopMode.OBSERVATION))
        while not watcher.should_stop():
            try:
                change = client.change(change_id)
            except ChangeNotFound:
                self._forget_refresh(change_id)
                watcher.print(self.i18n['snap.update.status_unavailable'].format(change_id))
                raise OperationOutcomeUnknown() from None

            if change is None:
                if not disconnected:
                    message = self.i18n['snap.update.reconnecting'].format(change_id)
                    watcher.print(message)
                    watcher.report_progress(Progress(Phase.WAITING, label, message, stop_mode=StopMode.OBSERVATION))
                    disconnected = True
                    sample = None
                time.sleep(RECONNECT_INTERVAL)
                continue

            if disconnected:
                watcher.print(self.i18n['snap.update.resuming'].format(change_id))
                disconnected = False

            status = change.get('status')
            if change.get('ready') is True:
                self._forget_refresh(change_id)
                if status == 'Done':
                    watcher.report_progress(Progress(Phase.FINALIZING, label))
                    watcher.print(self.i18n[f'{prefix}.done'].format(label))
                    return True
                if status == 'Error' or change.get('err'):
                    watcher.print(change.get('err') or self.i18n[f'{prefix}.failed'].format(label, status))
                    return False
                if status in ('Abort', 'Hold', 'Undone'):
                    watcher.print(self.i18n['snap.update.cancelled'].format(change_id))
                    raise UpgradeCancelled()
                watcher.print(self.i18n['snap.update.status_unavailable'].format(change_id))
                raise OperationOutcomeUnknown()

            tasks = change.get('tasks') or []
            running = [task for task in tasks if isinstance(task, dict) and task.get('status') in ('Doing', 'Undoing')]
            task = next((task for task in running if task.get('kind') not in
                         ('check-rerefresh', 'process-delayed-security-backend-effects')), None)
            task = task or (running[0] if running else {})
            progress, sample = self._task_progress(task, status, change_id, label, sample)
            if progress.detail and progress.detail != last_stage:
                last_stage = progress.detail
                if task.get('kind') == 'check-rerefresh' and status != 'Wait':
                    monitor = (task.get('id'), progress.detail)
                    if monitor not in logged_monitors:
                        logged_monitors.add(monitor)
                        watcher.print(progress.detail)
                else:
                    watcher.print(progress.detail)
            watcher.report_progress(replace(progress, stop_mode=StopMode.OBSERVATION))
            time.sleep(CHANGE_POLL_INTERVAL)

        watcher.finish_active_items(Outcome.UNKNOWN)
        watcher.print(self.i18n['snap.update.observation_cancelled'].format(change_id))
        raise UpgradeCancelled()

    def _task_progress(self, task, status, change_id, label, sample):
        if status == 'Wait':
            return Progress(Phase.WAITING, label, self.i18n['snap.update.waiting'].format(change_id)), None
        detail = task.get('summary') or ''
        if task.get('status') == 'Undoing' or status == 'Undoing':
            return Progress(Phase.ROLLING_BACK, label, detail), None
        kind = task.get('kind')
        phase = Phase.DOWNLOADING if kind == 'download-snap' else Phase.APPLYING
        progress = task.get('progress')
        if not isinstance(progress, dict):
            return Progress(phase, label, detail), None
        total, done = progress.get('total'), progress.get('done')
        measured = type(total) is int and type(done) is int and total > 1 and 0 <= done <= total
        if not measured:
            return Progress(phase, label, detail), None
        if phase is not Phase.DOWNLOADING:
            return Progress(phase, label, detail, percent=100 * done / total), None
        task_key = (task.get('id'), detail, total)
        now = time.monotonic()
        speed = None
        if sample and sample[0] == task_key and done >= sample[1] and now > sample[2]:
            speed = (done - sample[1]) / (now - sample[2])
        return Progress(phase, label, detail, bytes_done=done, bytes_total=total, bytes_per_second=speed), (task_key, done, now)

    def uninstall(self, pkg: SnapApplication, root_password: Optional[str], watcher: ProcessWatcher, disk_loader: DiskCacheLoader) -> TransactionResult:
        if snap.is_installed() and snapd.is_running():
            before = self._cleanup_snapshot(watcher) if pkg.type == 'app' and watcher.offer_optional_cleanup else None
            uninstalled = self._run_change((pkg.name,), watcher, verb='remove',
                                           command=lambda: snap.start_remove(pkg.name, root_password))

            if uninstalled:
                removed = [pkg]
                complete = self._cleanup_after_removal(pkg, before, root_password, watcher, removed)
                return TransactionResult(success=complete, installed=None, removed=removed)

        return TransactionResult.fail()

    def _cleanup_snapshot(self, watcher):
        client = SnapdClient(self.logger)
        try:
            return read_snapshot(client)
        except IncompleteInventory:
            watcher.print(self.i18n['snap.cleanup.incomplete'])
            return None
        finally:
            client.session.close()

    def _cleanup_after_removal(self, pkg, before, root_password, watcher, removed):
        if before is None or watcher.should_stop():
            return True
        if not any(status == 'active' and (not pkg.id or pkg.id == snap_id) and (not pkg.rev or pkg.rev == rev)
                   for rev, status, snap_id, _ in before.identities.get(pkg.name, ())):
            return True
        related = before.related_components(pkg.name)
        if not related:
            return True
        current = self._cleanup_snapshot(watcher)
        if current is None or pkg.name in current.identities:
            return True

        stable = {name for name in related if before.identities[name] == current.identities.get(name)}
        return self._confirm_cleanup(current, stable, root_password, watcher, removed, removed_app=pkg.name)

    def clean_unused(self, root_password, watcher):
        current = self._cleanup_snapshot(watcher)
        if current is None:
            return TransactionResult.fail()
        removed = []
        success = self._confirm_cleanup(current, current.components, root_password, watcher, removed)
        return TransactionResult(success=success, installed=None, removed=removed)

    def _confirm_cleanup(self, current, eligible, root_password, watcher, removed, *, removed_app=None):
        candidates = current.plan(eligible)
        if not candidates or watcher.should_stop():
            if removed_app is None and not candidates:
                watcher.print(self.i18n['snap.cleanup.none'])
            return True
        choices = MultipleSelectComponent(None, [InputOption(name, name) for name in candidates], max_per_line=1)
        prompt = 'snap.cleanup.choose' if removed_app else 'snap.cleanup.choose_standalone'
        if not watcher.request_confirmation(self.i18n['snap.cleanup.title'], self.i18n[prompt],
                                            components=[choices], count_selected=True,
                                            confirmation_label=self.i18n['snap.cleanup.remove'],
                                            deny_label=self.i18n['cancel'], window_cancel=True):
            return True

        pending = set(choices.get_selected_values()).intersection(candidates)
        if removed_app is None and current.plan(pending) and not user.is_root() and not root_password:
            valid, root_password = watcher.request_root_password()
            if not valid:
                raise UpgradeCancelled()
        while pending and not watcher.should_stop():
            def recheck():
                fresh = self._cleanup_snapshot(watcher)
                if fresh is None or removed_app in fresh.identities:
                    return ()
                eligible = {name for name in pending if current.identities[name] == fresh.identities.get(name)}
                return fresh.plan(eligible)

            plan = recheck()
            if not plan:
                break
            name = plan[0]

            def verify():
                latest = recheck()
                if not latest or latest[0] != name:
                    raise CleanupChanged()

            try:
                change = self._run_change((name,), watcher, verb='remove', verify=verify,
                                          command=lambda: snap.start_remove(name, root_password))
            except CleanupChanged:
                break
            except (OperationOutcomeUnknown, UpgradeCancelled):
                watcher.print(self.i18n['operation.outcome_unknown'])
                return False
            if not change:
                return False
            checked = self._cleanup_snapshot(watcher)
            if checked is None or name in checked.identities:
                watcher.print(self.i18n['operation.outcome_unknown'])
                return False
            removed.append(SnapApplication(id=current.identities[name][0][2], name=name, installed=True))
            pending.remove(name)
        if pending:
            watcher.print(self.i18n['snap.cleanup.kept'].format(', '.join(sorted(pending))))
        return True

    def get_managed_types(self) -> Set[Type[SoftwarePackage]]:
        return {SnapApplication}

    def get_info(self, pkg: SnapApplication) -> dict:
        info = {
            'description': pkg.description,
            'developer': pkg.developer,
            'license': pkg.license,
            'contact': pkg.contact,
            'snap-id': pkg.id,
            'name': pkg.name,
            'publisher': pkg.publisher,
            'revision': pkg.rev,
            'tracking': pkg.tracking,
            'channel': pkg.channel,
            'type': pkg.type
        }

        if pkg.update:
            info['target_revision'] = pkg.target_revision
            info['target_version'] = pkg.latest_version

        if pkg.installed:
            info['commands'] = sorted({c['name'] for c in pkg.snap_commands})
            state = pkg.launch_state
            info['launch_mode'] = self.i18n[state.reason] if state.reason else self.i18n[
                'launch.mode.terminal' if state.command.terminal else 'launch.mode.gui']
            if state.command:
                info.update(self.launcher.information(pkg))
                info['app_files'] = snap.application_files(pkg.name, state.command.selector, pkg.snap_commands)
                if info['app_files']:
                    info['binary_path'] = info['app_files'].location

            if pkg.installed_size:
                info['installed_size'] = get_human_size_str(pkg.installed_size)
        elif pkg.download_size:
            info['download_size'] = get_human_size_str(pkg.download_size)

        return info

    def get_history(self, pkg: SnapApplication) -> PackageHistory:
        raise Exception(f"'get_history' is not supported by {pkg.__class__.__name__}")

    def install(self, pkg: SnapApplication, root_password: Optional[str], disk_loader: DiskCacheLoader, watcher: ProcessWatcher) -> TransactionResult:
        # retrieving all installed so it will be possible to know the additional installed runtimes after the operation succeeds
        if not snap.is_installed():
            watcher.print("'snap' seems not to be installed")
            return TransactionResult.fail()

        if not snapd.is_running():
            watcher.print("'snapd' seems not to be running")
            return TransactionResult.fail()

        installed_names = {s['name'] for s in SnapdClient(self.logger).list_all_snaps()}

        client = SnapdClient(self.logger)
        snap_config = self.configman.get_config()

        try:
            channel = self._request_channel_installation(pkg=pkg, snap_config=snap_config, snapd_client=client, watcher=watcher)
        except StoreUnavailable:
            watcher.print(self.i18n['snap.action.channel.error.store'].format(pkg.name))
            channel = None
        except ChannelSelectionCancelled:
            watcher.print('Aborted by user')
            return TransactionResult.fail()
        pkg.channel = channel

        result = self._run_change((pkg.name,), watcher, channel, verb='install',
                                  command=lambda: snap.start_install(pkg.name, root_password, pkg.confinement, channel))

        if not result and result.change_id is None and not channel:
            channels = RE_AVAILABLE_CHANNELS.findall(result.output)
            if channels:
                opts = [InputOption(label=c, value=c) for c in channels]
                channel_select = SingleSelectComponent(type_=SelectViewType.RADIO, label='', options=opts, default_option=opts[0])
                body = f"<p>{self.i18n['snap.install.available_channels.message'].format(bold(self.i18n['stable']), bold(pkg.name))}.</p>"
                body += f"<p>{self.i18n['snap.install.available_channels.help']}:</p>"

                if watcher.request_confirmation(title=self.i18n['snap.install.available_channels.title'],
                                                body=body,
                                                components=[channel_select],
                                                confirmation_label=self.i18n['continue'],
                                                deny_label=self.i18n['cancel']):
                    pkg.channel = channel_select.get_selected()
                    result = self._run_change((pkg.name,), watcher, pkg.channel, verb='install',
                                              command=lambda: snap.start_install(pkg.name, root_password,
                                                                                 pkg.confinement, pkg.channel))

        return self._gen_installation_response(success=bool(result), pkg=pkg, installed=installed_names, disk_loader=disk_loader)

    def _gen_installation_response(self, success: bool, pkg: SnapApplication, installed: Set[str], disk_loader: DiskCacheLoader):
        if success:
            try:
                current = self.read_installed_after_transaction(disk_loader, internet_available=False).installed
            except Exception:
                self.logger.exception('Could not reload installed Snap %s', pkg.name)
                current = []
            primary = next((model for model in current if model.name == pkg.name), None)
            if primary:
                others = [model for model in current if model.name != pkg.name and model.name not in installed]
                return TransactionResult(True, [primary, *others], [])
            return TransactionResult(True, [pkg], [])
        return TransactionResult.fail()

    def is_enabled(self) -> bool:
        return self.enabled

    def set_enabled(self, enabled: bool):
        self.enabled = enabled

    def can_work(self) -> Tuple[bool, Optional[str]]:
        return (True, None) if snap.is_installed() else (False, self.i18n['missing_dep'].format(dep=bold('snap')))

    def requires_root(self, action: SoftwareAction, pkg: SnapApplication) -> bool:
        return action not in (SoftwareAction.PREPARE, SoftwareAction.SEARCH)

    def change_channel(self, pkg: SnapApplication, root_password: Optional[str], watcher: ProcessWatcher) -> bool:
        try:
            channel = self._request_channel_installation(pkg=pkg,
                                                         snap_config=None,
                                                         snapd_client=SnapdClient(self.logger),
                                                         watcher=watcher,
                                                         exclude_current=True)

        except StoreUnavailable:
            watcher.show_message(title=self.i18n['snap.action.channel.label'],
                                 body=self.i18n['snap.action.channel.error.store'].format(escape(pkg.name)),
                                 type_=MessageType.WARNING)
            return False
        except ChannelSelectionCancelled:
            return False
        if not channel:
            watcher.show_message(title=self.i18n['snap.action.channel.label'],
                                 body=self.i18n['snap.action.channel.error.no_channel'].format(escape(pkg.name)))
            return False
        return bool(self._refresh((pkg.name,), root_password, watcher, channel))

    def prepare(self, task_manager: TaskManager, root_password: Optional[str], internet_available: bool):
        if self.context.initialize_backend_config:
            CreateConfigFile(taskman=task_manager, configman=self.configman, i18n=self.i18n,
                             task_icon_path=get_icon_path(), logger=self.logger).start()

    def _updates(self, client, installed, online):
        active = {(row['name'], row['id']): row for row in installed
                  if row.get('name') and row.get('id') and row.get('status', 'active') == 'active'}
        if not active:
            return {}, True
        updates = {}
        candidates, checked = self.update_cache.candidates(client, installed, online)
        for candidate in candidates:
            if not isinstance(candidate, dict) or not all(isinstance(candidate.get(field), str)
                                                         for field in ('name', 'id')):
                checked = False
                continue
            key = candidate['name'], candidate['id']
            row = active.get(key)
            if row:
                current = revision(row.get('revision'))
                target = revision(candidate.get('revision'))
                if not current or not target:
                    checked = False
                elif current != target:
                    version = candidate.get('version')
                    updates[key] = (version if isinstance(version, str) and version else row.get('version'), target)
        return updates, checked

    def list_updates(self, internet_available: bool) -> List[PackageUpdate]:
        if not snap.is_installed() or not snapd.is_running():
            return self._checked_packages(SearchResult([], None, 0, inventory_state=InventoryState.FAILED))
        rows = self._checked_packages(self._inventory(SnapdClient(self.logger), internet_available))
        return [PackageUpdate(pkg_id=pkg.id, name=pkg.name, version=pkg.latest_version, pkg_type='Snap',
                              revision=pkg.target_revision) for pkg in rows if pkg.update and not pkg.updates_ignored]

    def list_warnings(self, internet_available: bool) -> Optional[List[str]]:
        if not snapd.is_running():
            snap_bold = bold('Snap')
            return [self.i18n['snap.notification.snapd_unavailable'].format(bold('snapd'), snap_bold),
                    self.i18n['snap.notification.snap.disable'].format(snap_bold,
                                                                       bold(f"{self.i18n['settings'].capitalize()} > {self.i18n['core.config.tab.types']}"))]
        elif internet_available and SnapdClient(self.logger).query('snapd') is None:
            return [self.i18n['snap.notifications.api.unavailable'].format(bold('Snaps'), bold('Snap'))]

    def _map_to_app(self, app_json: dict, installed: bool) -> SnapApplication:
        publisher = app_json.get('publisher') or {}
        app = SnapApplication(id=app_json.get('id'),
                              name=app_json.get('name'),
                              license=app_json.get('license'),
                              version=app_json.get('version'),
                              latest_version=app_json.get('version'),
                              description=app_json.get('description', app_json.get('summary')),
                              installed=installed,
                              rev=revision(app_json.get('revision')),
                              publisher=publisher.get('display-name', publisher.get('username')),
                              verified_publisher=publisher.get('validation') == 'verified',
                              icon_url=app_json.get('icon'),
                              screenshots={m['url'] for m in app_json.get('media', []) if m['type'] == 'screenshot'},
                              download_size=app_json.get('download-size'),
                              channel=app_json.get('channel'),
                              tracking=app_json.get('tracking-channel'),
                              confinement=app_json.get('confinement'),
                              app_type=app_json.get('type'),
                              installed_size=app_json.get('installed-size'))

        app.install_date = app_json.get('install-date')
        app.status = PackageStatus.READY
        return app

    def is_default_enabled(self) -> bool:
        return True

    def launch(self, pkg: SnapApplication):
        # snap run has no separate instance acknowledgement. Check the selected
        # command against snapd without changing the saved profile or its arguments.
        if pkg.can_be_run() and pkg.launch_state.command.selector:
            client = SnapdClient(self.logger)
            try:
                commands = client.list_commands(pkg.name)
            finally:
                client.session.close()
            choices = snap.launch_choices(pkg.name, pkg.id, commands)
            if pkg.launch_state.command.selector not in dict(choices):
                raise RuntimeError(self.i18n['launch.command_unavailable'])
        self.launcher.launch(pkg)

    def configure_launch(self, pkg, root_password, watcher):
        return bool(pkg.launch_choices) and self.launcher.configure(pkg, watcher)

    def get_screenshots(self, pkg: SnapApplication) -> Generator[str, None, None]:
        if pkg.screenshots:
            yield from pkg.screenshots

    def get_settings(self) -> Optional[Generator[SettingsView, None, None]]:
        snap_config = self.configman.get_config()

        install_channel = new_select(label=self.i18n['snap.config.install_channel'],
                                     opts=[(self.i18n['yes'].capitalize(), True, None),
                                           (self.i18n['no'].capitalize(), False, None)],
                                     value=bool(snap_config['install_channel']),
                                     id_='snap_install_channel',
                                     tip=self.i18n['snap.config.install_channel.tip'])

        panel = PanelComponent([FormComponent([install_channel], self.i18n['installation'].capitalize())])
        yield SettingsView(self, panel)

    def save_settings(self, component: PanelComponent) -> Tuple[bool, Optional[List[str]]]:
        config_ = self.configman.get_config()

        form = component.get_component_by_idx(0, FormComponent)
        config_['install_channel'] = form.get_component('snap_install_channel', SingleSelectComponent).get_selected()

        try:
            self.configman.save_config(config_)
            return True, None
        except Exception:
            return False, [traceback.format_exc()]

    def _request_channel_installation(self, pkg: SnapApplication, snap_config: Optional[dict], snapd_client: SnapdClient, watcher: ProcessWatcher, exclude_current: bool = False) -> Optional[str]:
        if snap_config is None or snap_config['install_channel']:
            name = pkg.name.split('_', 1)[0]
            results = snapd_client.find_by_name(name)
            if results is None:
                raise StoreUnavailable()
            data = [row for row in results if row.get('name') == name]

            if not data:
                self.logger.warning(f"snapd client could find a match for name '{pkg.name}' when retrieving its channels")
            else:
                if not data[0].get('channels'):
                    self.logger.info(f"No channel available for '{pkg.name}'. Skipping selection.")
                else:
                    tracked = pkg.tracking or pkg.channel
                    if tracked:
                        current_channel = tracked if '/' in tracked else f'latest/{tracked}'
                    else:
                        current_channel = f"latest/{data[0].get('channel', 'stable')}"

                    opts = []
                    def_opt = None
                    for channel in sorted(data[0]['channels'].keys()):
                        if exclude_current:
                            if channel != current_channel:
                                opts.append(InputOption(label=channel, value=channel))
                        else:
                            op = InputOption(label=channel, value=channel)
                            opts.append(op)

                            if not def_opt and channel == current_channel:
                                def_opt = op

                    if not opts:
                        self.logger.info(f"No different channel available for '{pkg.name}'. Skipping selection.")
                        return

                    select = SingleSelectComponent(label='',
                                                   options=opts,
                                                   default_option=def_opt if def_opt else opts[0],
                                                   type_=SelectViewType.RADIO)

                    if not watcher.request_confirmation(title=self.i18n['snap.install.available_channels.title'],
                                                        body=self.i18n['snap.install.channel.body'] + ':',
                                                        components=[select],
                                                        confirmation_label=self.i18n['proceed'].capitalize(),
                                                        deny_label=self.i18n['cancel'].capitalize()):
                        raise ChannelSelectionCancelled()
                    else:
                        return select.get_selected()
