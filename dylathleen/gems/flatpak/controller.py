import os
import re
import shlex
import subprocess
import traceback
from datetime import datetime
from html import escape
from operator import attrgetter
from pathlib import Path
from typing import List, Set, Type, Tuple, Optional, Generator, Dict

from dylathleen.api import user
from dylathleen.api.abstract.controller import InventoryState, SearchResult, SoftwareManager, ApplicationContext, UpgradeRequirements, \
    UpgradeRequirement, TransactionResult, SoftwareAction, SettingsView, SettingsController
from dylathleen.api.abstract.disk import DiskCacheLoader
from dylathleen.api.abstract.handler import ProcessWatcher, TaskManager
from dylathleen.api.abstract.model import PackageHistory, PackageUpdate, SoftwarePackage, \
    PackageStatus, CustomSoftwareAction
from dylathleen.api.abstract.view import MessageType, FileChooserComponent, FormComponent, SingleSelectComponent, \
    InputOption, SelectViewType, PanelComponent, ViewComponentAlignment
from dylathleen.api.progress import Outcome, Phase, Progress
from dylathleen.commons.application_names import flatpak_names
from dylathleen.commons.boot import CreateConfigFile
from dylathleen.commons.command_launcher import LauncherError
from dylathleen.commons.html import strip_html, bold
from dylathleen.commons.launcher_settings import LauncherSettings
from dylathleen.commons.system import ProcessHandler
from dylathleen.daemon.client import UpgradeCancelled
from dylathleen.gems.flatpak import flatpak, transaction, CONFIG_FILE, UPDATES_IGNORED_FILE, FLATPAK_CONFIG_DIR, \
    EXPORTS_PATH, \
    get_icon_path, VERSION_1_5, VERSION_1_12
from dylathleen.gems.flatpak.config import FlatpakConfigManager
from dylathleen.gems.flatpak.constants import FLATHUB_API_URL
from dylathleen.gems.flatpak.model import FlatpakApplication
from dylathleen.gems.flatpak.inventory import application_files, deployments, inventory
from dylathleen.gems.flatpak.launchers import FlatpakTarget
from dylathleen.gems.flatpak.worker import FlatpakAsyncDataLoader

DATE_FORMAT = '%Y-%m-%dT%H:%M:%S.000Z'
RE_INSTALL_REFS = re.compile(r'\d+\)\s+(.+)')


class FlatpakManager(SoftwareManager, SettingsController):

    def __init__(self, context: ApplicationContext):
        super(FlatpakManager, self).__init__(context=context)
        self.i18n = context.i18n
        self.api_cache = context.cache_factory.new(None)
        context.disk_loader_factory.map(FlatpakApplication, self.api_cache)
        self.enabled = True
        self.http_client = context.http_client
        self.logger = context.logger
        self.configman = FlatpakConfigManager()
        self._action_full_update: Optional[CustomSoftwareAction] = None

    def get_managed_types(self) -> Set["type"]:
        return {FlatpakApplication}

    def _map_to_model(self, app_json: dict, installed: bool, disk_loader: Optional[DiskCacheLoader], internet: bool = True) -> Tuple[FlatpakApplication, Optional[FlatpakAsyncDataLoader]]:

        app = FlatpakApplication(**app_json, i18n=self.i18n)
        app.installed = installed
        if not app.is_application():
            return app, None
        app.application_title, app.local_developer = flatpak_names(app, getattr(self.i18n, 'current_key', None))
        api_data = self.api_cache.get(app.get_cache_key())
        expires = api_data.get('expires_at') if isinstance(api_data, dict) else None
        if isinstance(api_data, dict) and (expires is None or isinstance(expires, datetime) and expires > datetime.utcnow()):
            app.fill_cached_data(api_data)
            # Old disk entries can populate memory during an offline read.
            # A missing key differs from a fresh API answer with no developer.
            if app.local_developer or 'developer_name' in api_data:
                return app, None
        elif disk_loader and installed:
            # Finish reading this deployment before the API worker can replace it.
            try:
                disk_loader.fill(app, sync=True)
            except (OSError, ValueError):
                self.logger.warning('Could not read Flatpak metadata for %s', app.id)

        if internet and app.origin == 'flathub':
            data_loader = FlatpakAsyncDataLoader(app=app, api_cache=self.api_cache, manager=self,
                                                 context=self.context)
            app.status = PackageStatus.LOADING_DATA
            data_loader.start()
            return app, data_loader
        return app, None

    def _get_search_remote(self) -> str:
        remotes = flatpak.list_remotes()
        preferred = 'system' if self.context.root_user else self.configman.get_config()['installation_level']

        if preferred in remotes and remotes[preferred]:
            remote_level = preferred
        elif remotes['system']:
            remote_level = 'system'
        elif remotes['user']:
            remote_level = 'user'
        else:
            remote_level = 'user'
            ProcessHandler().handle_simple(flatpak.set_default_remotes(remote_level))

        return remote_level

    def search(self, words: str, disk_loader: DiskCacheLoader, limit: int = -1) -> SearchResult:
        remote_level = self._get_search_remote()
        found = flatpak.search(words, remote_level)
        ids = {row['id'] for row in found}
        term = words.casefold()
        rows = [row for row in deployments(False) if not row['runtime'] and (
            row['id'] in ids or any(term in row[key].casefold() for key in ('id', 'name', 'description')))]
        keys = ('id', 'arch', 'branch', 'origin', 'installation')
        deployed = {tuple(row[key] for key in keys) for row in rows}
        if limit > 0:
            rows = rows[:limit]
        ignored = self._read_ignored_updates()
        installed = [self._map_to_model(row, True, disk_loader)[0] for row in rows]
        for model in installed:
            model.updates_ignored = model.get_update_ignore_key() in ignored
        available = [row for row in found if tuple(row[key] for key in keys) not in deployed]
        if limit > 0:
            available = available[:max(0, limit - len(installed))]
        new = [self._map_to_model(row, False, disk_loader)[0] for row in available]
        return SearchResult(installed, new, len(installed) + len(new))

    def read_installed(self, disk_loader: Optional[DiskCacheLoader], limit: int = -1, only_apps: bool = False, pkg_types: Set[Type[SoftwarePackage]] = None,
                       internet_available: bool = None, wait_async_data: bool = False) -> SearchResult:
        models = []
        loaders = []
        ignored = self._read_ignored_updates()
        rows, complete, checked = deployments(internet_available, with_status=True)
        for row in rows:
            model, loader = self._map_to_model(row, True, disk_loader, internet_available)
            model.updates_ignored = model.get_update_ignore_key() in ignored
            models.append(model)
            if loader and wait_async_data:
                loaders.append(loader)
        for loader in loaders:
            loader.join()
        state = InventoryState.UNCHECKED
        if not complete:
            state = InventoryState.INCOMPLETE
        elif internet_available and checked:
            state = InventoryState.CHECKED
        return SearchResult(models, None, len(models), inventory_state=state)

    def downgrade(self, pkg: FlatpakApplication, root_password: Optional[str], watcher: ProcessWatcher) -> bool:
        if not self._make_exports_dir(watcher):
            return False

        watcher.report_progress(Progress(Phase.PREPARING, pkg.name, self.i18n['flatpak.downgrade.commits']))

        history = self.get_history(pkg, full_commit_str=True)

        if history.pkg_status_idx < 0 or history.pkg_status_idx + 1 >= len(history.history):
            watcher.show_message(self.i18n['flatpak.downgrade.impossible.title'],
                                 self.i18n['flatpak.downgrade.impossible.body'].format(bold(pkg.name)),
                                 MessageType.ERROR)
            return False

        commit = history.history[history.pkg_status_idx + 1]['commit']
        result = transaction.run_user(pkg.installation, 'update', (pkg.ref,), watcher,
                                      commit=commit, names={pkg.ref: pkg.name})
        if result is None:
            result, _ = transaction.run_cli(flatpak.downgrade(app_ref=pkg.ref, commit=commit, installation=pkg.installation,
                                                            root_password=root_password, version=flatpak.get_version()),
                                            watcher, Phase.ROLLING_BACK)
        return result

    def clean_cache_for(self, pkg: FlatpakApplication):
        super(FlatpakManager, self).clean_cache_for(pkg)
        self.api_cache.delete(pkg.get_cache_key())

    def upgrade(self, requirements: UpgradeRequirements, root_password: Optional[str], watcher: ProcessWatcher) -> bool:
        flatpak_version = flatpak.get_version()

        if not self._make_exports_dir(watcher):
            return False

        groups = {}
        for req in requirements.to_upgrade:
            pkg = req.pkg
            origin = pkg.origin if pkg.update_component else None
            groups.setdefault((pkg.installation, origin), []).append(pkg)

        success = True
        for (installation, origin), packages in groups.items():
            if watcher.should_stop():
                return False
            watcher.begin_items(packages)
            refs = tuple(dict.fromkeys(pkg.base_ref if pkg.partial and flatpak_version < VERSION_1_5 else pkg.ref
                                       for pkg in packages))
            updated = False
            try:
                verb = 'update' if origin is None else 'install'
                updated = transaction.run_user(installation, verb, refs, watcher, origin=origin,
                                               names={pkg.ref: pkg.name for pkg in packages})
                if updated is None:
                    if origin is None:
                        process = flatpak.update(refs, installation, flatpak_version, related=True, deps=True)
                    else:
                        process = flatpak.install_refs(refs, origin, installation, flatpak_version)
                    updated, _ = transaction.run_cli(process, watcher)
            except (OSError, subprocess.SubprocessError) as error:
                self.logger.exception("Could not upgrade Flatpak refs %s (%s)", refs, installation)
                watcher.print(str(error))
            if not updated:
                self.logger.warning("Could not upgrade Flatpak refs %s (%s)", refs, installation)
            watcher.report_progress(Progress(Phase.FINALIZING))
            success = self._upgrade_outcomes(installation, packages, updated, watcher) and success
        return success

    def _upgrade_outcomes(self, scope, packages, success, watcher, *, global_update=False):
        try:
            actual = {(row['ref'], row['origin']): row['commit'] for row in inventory(scope, False)}
        except (OSError, subprocess.SubprocessError):
            self.logger.exception("Could not verify the Flatpak deployment (%s)", scope)
            actual = {}
        complete = success
        for pkg in packages:
            current = actual.get((pkg.ref, pkg.origin))
            target = getattr(pkg, 'target_commit', None)
            installed = getattr(pkg, 'commit', None)
            # libflatpak queues full IDs, whereas flatpak list reports only the first 12 characters.
            if current and len(current) == 12 and installed and len(installed) == 64:
                full = flatpak.get_commit(pkg.ref, scope)
                current = full if full and full.startswith(current) else None
            if current and current != installed and (current == target or success):
                if global_update:
                    # Only the temporary global queue owns this model. Record the observed deployment.
                    pkg.commit = current
                outcome = Outcome.SUCCESS
            elif current and current == installed and success:
                outcome = Outcome.SKIPPED
                watcher.print(self.i18n['flatpak.progress.unchanged'].format(pkg.name))
            elif watcher.should_stop():
                outcome = Outcome.CANCELLED
            elif not success and len(packages) == 1:
                outcome = Outcome.FAILED
            else:
                outcome = Outcome.UNKNOWN
                watcher.print(self.i18n['flatpak.progress.unverified'].format(pkg.name))
                complete = False
            watcher.finish_items((pkg,), outcome)
        return complete

    def uninstall(self, pkg: FlatpakApplication, root_password: Optional[str], watcher: ProcessWatcher, disk_loader: DiskCacheLoader) -> TransactionResult:

        if not self._make_exports_dir(watcher):
            return TransactionResult.fail()

        flatpak_version = flatpak.get_version()
        uninstalled = transaction.run_user(pkg.installation, 'uninstall', (pkg.ref,), watcher, names={pkg.ref: pkg.name})
        if uninstalled is None:
            uninstalled, _ = transaction.run_cli(flatpak.uninstall(pkg.ref, pkg.installation, flatpak_version), watcher)

        if uninstalled:
            if pkg.can_be_run():
                try:
                    LauncherSettings(self.i18n).cleanup(FlatpakTarget.for_package(pkg), watcher)
                except LauncherError:
                    pass
            self.revert_ignored_update(pkg)
            return TransactionResult(success=True, installed=None, removed=[pkg])

        return TransactionResult.fail()

    def get_info(self, app: FlatpakApplication) -> dict:
        if app.installed:
            if app.update_component:
                app_info = {'id': app.id,
                            'name': app.name,
                            'branch': app.branch,
                            'installation': app.installation,
                            'origin': app.origin,
                            'arch': app.arch,
                            'ref': app.ref,
                            'type': 'runtime' if app.runtime else self.i18n['unknown']}
            else:
                version = flatpak.get_version()
                id_ = app.base_id if app.partial and version < VERSION_1_5 else app.id
                app_info = flatpak.get_app_info_fields(id_, app.branch, app.installation)

                if app.partial and version < VERSION_1_5:
                    app_info['id'] = app.id
                    app_info['ref'] = app.ref

                app_info['name'] = app.name
                app_info['type'] = 'runtime' if app.runtime else 'app'
                app_info['description'] = strip_html(app.description) if app.description else ''

                if app.installation:
                    app_info['installation'] = app.installation

                if app_info.get('installed'):
                    app_info['installed'] = app_info['installed'].replace('?', ' ')

            if app.can_be_run():
                args = flatpak.launch_args(app)
                app_info['launch_command'] = shlex.join(args)
                app_info['app_files'] = application_files(app.installation, app.ref or app.id)

            return app_info
        else:
            if app.origin != 'flathub':
                return {'id': app.id, 'origin': app.origin, 'branch': app.branch}
            data = self.http_client.get_json(f'{FLATHUB_API_URL}/{app.id}') or {}
            info = {key: data[key] for key in ('id', 'name', 'summary', 'developer_name',
                                                'project_license') if data.get(key)}
            if data.get('description'):
                info['description'] = strip_html(data['description'])
            return info

    def get_history(self, pkg: FlatpakApplication, full_commit_str: bool = False) -> PackageHistory:
        current = flatpak.get_commit(pkg.ref, pkg.installation)
        commits = flatpak.get_app_commits_data(pkg.ref, pkg.origin, pkg.installation)
        status_idx = next((idx for idx, data in enumerate(commits) if data['commit'] == current), -1)
        if not full_commit_str:
            for entry in commits:
                entry['commit'] = entry['commit'][:8]

        return PackageHistory(pkg=pkg, history=commits, pkg_status_idx=status_idx)

    def _make_exports_dir(self, watcher: ProcessWatcher) -> bool:
        if not os.path.exists(EXPORTS_PATH):
            self.logger.info("Creating dir '{}'".format(EXPORTS_PATH))
            watcher.print('Creating dir {}'.format(EXPORTS_PATH))
            try:
                Path(EXPORTS_PATH).mkdir(parents=True, exist_ok=True)
            except Exception:
                watcher.print('Error while creating the directory {}'.format(EXPORTS_PATH))
                return False

        return True

    def install(self, pkg: FlatpakApplication, root_password: Optional[str], disk_loader: DiskCacheLoader, watcher: ProcessWatcher) -> TransactionResult:
        if not self.context.root_user:
            flatpak_config = self.configman.get_config()
            install_level = flatpak_config['installation_level']
        else:
            install_level = 'system'

        if install_level is not None:
            self.logger.info("Default Flaptak installation level defined: {}".format(install_level))

            if install_level not in ('user', 'system'):
                watcher.show_message(title=self.i18n['error'].capitalize(),
                                     body=self.i18n['flatpak.install.bad_install_level.body'].format(field=bold('installation_level'),
                                                                                                     file=bold(CONFIG_FILE)),
                                     type_=MessageType.ERROR)
                return TransactionResult(success=False, installed=[], removed=[])

            installation = install_level
        else:
            user_level = watcher.request_confirmation(title=self.i18n['flatpak.install.install_level.title'],
                                                      body=self.i18n['flatpak.install.install_level.body'].format(bold(pkg.name)),
                                                      confirmation_label=self.i18n['no'].capitalize(),
                                                      deny_label=self.i18n['yes'].capitalize(),
                                                      reverse_button_order=True)
            installation = 'user' if user_level else 'system'

        remotes = flatpak.list_remotes()

        handler = ProcessHandler(watcher)

        if installation == 'user' and not remotes['user']:
            handler.handle_simple(flatpak.set_default_remotes('user'))
        elif installation == 'system' and not remotes['system']:
            if user.is_root():
                handler.handle_simple(flatpak.set_default_remotes('system'))
            else:
                valid, user_password = watcher.request_root_password()
                if not valid:
                    watcher.print('Operation aborted')
                    return TransactionResult(success=False, installed=[], removed=[])
                else:
                    if not handler.handle_simple(flatpak.set_default_remotes('system', user_password))[0]:
                        watcher.show_message(title=self.i18n['error'].capitalize(),
                                             body=self.i18n['flatpak.remotes.system_flathub.error'],
                                             type_=MessageType.ERROR)
                        watcher.print("Operation cancelled")
                        return TransactionResult(success=False, installed=[], removed=[])

        if not self._make_exports_dir(watcher):
            return TransactionResult.fail()

        try:
            before = {(row['ref'], row['origin']) for row in inventory(installation, False)}
        except (OSError, subprocess.SubprocessError) as error:
            self.logger.warning('Cannot read Flatpak installation before installing %s: %s', pkg.id, error)
            return TransactionResult.fail()

        version = flatpak.get_version()
        # Search results include a branch and the architecture used for the search.
        ref = pkg.ref or ('/'.join(('app', pkg.id, pkg.arch or '', pkg.branch)) if pkg.branch else pkg.id)
        installed = transaction.run_user(installation, 'install', (ref,), watcher,
                                         origin=pkg.origin, names={ref: pkg.name})
        output = ''
        if installed is None:
            installed, output = transaction.run_cli(flatpak.install(ref, pkg.origin, installation, version), watcher)
        if not installed and 'error: No ref chosen to resolve matches' in output:
            refs = RE_INSTALL_REFS.findall(output)
            if len(refs) > 1:
                options = [InputOption(label=option, value=option.strip()) for option in refs]
                select = SingleSelectComponent(type_=SelectViewType.RADIO, options=options,
                                               default_option=options[0], label='')
                if watcher.request_confirmation(title=self.i18n['flatpak.install.ref_choose.title'],
                                                body=self.i18n['flatpak.install.ref_choose.body'].format(bold(pkg.name)),
                                                components=[select], confirmation_label=self.i18n['proceed'].capitalize(),
                                                deny_label=self.i18n['cancel'].capitalize()):
                    ref = select.get_selected()
                    installed, output = transaction.run_cli(flatpak.install(ref, pkg.origin, installation, version), watcher)
        if not installed:
            return TransactionResult.fail()

        try:
            current = inventory(installation, False)
        except (OSError, subprocess.SubprocessError) as error:
            self.logger.warning('Cannot read Flatpak installation after installing %s: %s', pkg.id, error)
            return TransactionResult.fail()

        primary = next((row for row in current if row['ref'] == ref and row['origin'] == pkg.origin), None)
        if primary is None:
            primary = next((row for row in current if row['id'] == pkg.id and not row['runtime']
                            and row['origin'] == pkg.origin and (not pkg.branch or row['branch'] == pkg.branch)
                            and (not pkg.arch or row['arch'] == pkg.arch)), None)
        if primary is None:
            self.logger.warning('Flatpak did not report the installed deployment for %s', pkg.id)
            return TransactionResult.fail()

        added = [row for row in current if row is not primary and (row['ref'], row['origin']) not in before]
        models = [self._map_to_model(row, True, disk_loader, internet=False)[0] for row in [primary, *added]]
        return TransactionResult(True, models, [])

    def is_enabled(self):
        return self.enabled

    def set_enabled(self, enabled: bool):
        self.enabled = enabled

    def can_work(self) -> Tuple[bool, Optional[str]]:
        version = flatpak.get_version()
        return (True, None) if version and version >= VERSION_1_12 else (False, self.i18n['missing_dep'].format(dep=bold('Flatpak ≥ 1.12')))

    def requires_root(self, action: SoftwareAction, pkg: FlatpakApplication) -> bool:
        return action == SoftwareAction.DOWNGRADE and pkg.installation == 'system'

    def prepare(self, task_manager: TaskManager, root_password: Optional[str], internet_available: bool):
        if self.context.initialize_backend_config:
            CreateConfigFile(taskman=task_manager, configman=self.configman, i18n=self.i18n,
                             task_icon_path=get_icon_path(), logger=self.logger).start()

    def list_updates(self, internet_available: bool) -> List[PackageUpdate]:
        result = self.read_installed(None, internet_available=internet_available, wait_async_data=True)
        return self._inventory_updates(result)

    def list_warnings(self, internet_available: bool) -> Optional[List[str]]:
        pass

    def is_default_enabled(self) -> bool:
        return True

    def launch(self, pkg: FlatpakApplication):
        ref = pkg.ref or '/'.join(filter(None, (pkg.id, pkg.arch, pkg.branch)))
        try:
            started = flatpak.run(pkg)
        except TimeoutError:
            raise RuntimeError(self.i18n['flatpak.launch.unconfirmed'].format(ref, pkg.installation)) from None
        if not started:
            raise RuntimeError(self.i18n['flatpak.launch.failed'].format(ref, pkg.installation))

    def configure_launch(self, pkg, root_password, watcher):
        if not pkg.can_be_run():
            return False
        settings = LauncherSettings(self.i18n)
        try:
            target = FlatpakTarget.for_package(pkg)
        except LauncherError as error:
            settings.error(watcher, error)
            return False
        return settings.configure(target, watcher)

    def get_screenshots(self, pkg: FlatpakApplication) -> Generator[str, None, None]:
        if pkg.origin != 'flathub':
            return
        screenshots_url = f'{FLATHUB_API_URL}/{pkg.id}'

        try:
            res = self.http_client.get_json(screenshots_url)

            if res and res.get('screenshots'):
                for s in res['screenshots']:
                    sizes = s.get('sizes') or []
                    if sizes and sizes[0].get('src'):
                        yield sizes[0]['src']

        except Exception as e:
            if e.__class__.__name__ == 'JSONDecodeError':
                self.context.logger.error("Could not decode json from '{}'".format(screenshots_url))
            else:
                traceback.print_exc()

    def get_settings(self) -> Optional[Generator[SettingsView, None, None]]:
        if not self.context.root_user:
            fields = []

            flatpak_config = self.configman.get_config()

            install_opts = [InputOption(label=self.i18n['flatpak.config.install_level.system'].capitalize(),
                                        value='system',
                                        tooltip=self.i18n['flatpak.config.install_level.system.tip']),
                            InputOption(label=self.i18n['flatpak.config.install_level.user'].capitalize(),
                                        value='user',
                                        tooltip=self.i18n['flatpak.config.install_level.user.tip']),
                            InputOption(label=self.i18n['ask'].capitalize(),
                                        value=None,
                                        tooltip=self.i18n['flatpak.config.install_level.ask.tip'].format(app=self.context.app_name))]
            fields.append(SingleSelectComponent(label=self.i18n['flatpak.config.install_level'],
                                                options=install_opts,
                                                default_option=[o for o in install_opts if o.value == flatpak_config['installation_level']][0],
                                                max_per_line=len(install_opts),
                                                type_=SelectViewType.COMBO,
                                                alignment=ViewComponentAlignment.CENTER,
                                                id_='install'))

            yield SettingsView(self, PanelComponent([FormComponent(fields, self.i18n['installation'].capitalize())]))

    def save_settings(self, component: PanelComponent) -> Tuple[bool, Optional[List[str]]]:
        flatpak_config = self.configman.get_config()
        form = component.get_component_by_idx(0, FormComponent)
        flatpak_config['installation_level'] = form.get_component('install', SingleSelectComponent).get_selected()

        try:
            self.configman.save_config(flatpak_config)
            return True, None
        except Exception:
            return False, [traceback.format_exc()]

    def get_upgrade_requirements(self, pkgs: List[FlatpakApplication], root_password: Optional[str], watcher: ProcessWatcher) -> UpgradeRequirements:
        from dylathleen.gems.flatpak.preview import download_bounds

        to_update = [UpgradeRequirement(pkg=p) for p in self.sort_update_order(pkgs)]
        requirements = UpgradeRequirements(None, None, to_update, [])
        for scope in {p.installation for p in pkgs}:
            selected = {req.pkg.ref: req for req in to_update if req.pkg.installation == scope}
            bounds = download_bounds(scope, [req.pkg for req in selected.values()])
            for ref, size in bounds.items():
                req = selected.get(ref)
                if req is None:
                    pkg = FlatpakApplication(id=ref, name=ref, ref=ref, installation=scope)
                    req = UpgradeRequirement(pkg)
                    requirements.related_downloads.append(req)
                req.required_size = size
                req.download_is_upper_bound = size is not None
        return requirements

    def sort_update_order(self, pkgs: List[FlatpakApplication]) -> List[FlatpakApplication]:
        runtimes, apps = set(), set()

        for p in pkgs:
            if p.runtime:
                runtimes.add(p)
            else:
                apps.add(p)

        sorted_list = []
        for comps in (runtimes, apps):
            if comps:
                comp_list = list(comps)
                comp_list.sort(key=attrgetter('installation', 'name', 'id'))
                sorted_list.extend(comp_list)

        return sorted_list

    def _read_ignored_updates(self) -> Set[str]:
        ignored = set()
        if os.path.exists(UPDATES_IGNORED_FILE):
            with open(UPDATES_IGNORED_FILE) as f:
                ignored_txt = f.read()

            for l in ignored_txt.split('\n'):
                if l:
                    line_clean = l.strip()

                    if line_clean:
                        ignored.add(line_clean)

        return ignored

    def _write_ignored_updates(self, keys: Set[str]):
        Path(FLATPAK_CONFIG_DIR).mkdir(parents=True, exist_ok=True)
        ignored_list = [*keys]
        ignored_list.sort()

        with open(UPDATES_IGNORED_FILE, 'w+') as f:
            if ignored_list:
                for ignored in ignored_list:
                    f.write('{}\n'.format(ignored))
            else:
                f.write('')

    def ignore_update(self, pkg: FlatpakApplication):
        ignored_keys = self._read_ignored_updates()

        pkg_key = pkg.get_update_ignore_key()

        if pkg_key not in ignored_keys:
            ignored_keys.add(pkg_key)
            self._write_ignored_updates(ignored_keys)

        pkg.updates_ignored = True

    def revert_ignored_update(self, pkg: FlatpakApplication):
        ignored_keys = self._read_ignored_updates()

        if ignored_keys:
            pkg_key = pkg.get_update_ignore_key()

            if pkg_key in ignored_keys:
                ignored_keys.remove(pkg_key)
                self._write_ignored_updates(ignored_keys)

        pkg.updates_ignored = False

    def gen_custom_actions(self) -> Generator[CustomSoftwareAction, None, None]:
        yield self.action_full_update
        yield CustomSoftwareAction('flatpak.file.title', 'flatpak.file.status', get_icon_path(), 'install_file',
                                   requires_root=False, requires_confirmation=False, cancellable=True,
                                   i18n_description_key='flatpak.file.description')
        yield CustomSoftwareAction(i18n_label_key='flatpak.cleanup.title',
                                   i18n_status_key='flatpak.cleanup.status',
                                   manager=self, icon_path=get_icon_path(),
                                   manager_method='clean_unused', requires_root=False,
                                   requires_confirmation=False)

    def install_file(self, root_password, watcher):
        tr = self.i18n
        picker = FileChooserComponent(label=tr['file'].capitalize(), allowed_extensions={'flatpak', 'flatpakref'})
        options = [InputOption(tr['launcher.' + scope], scope) for scope in ('user', 'system')]
        destination = SingleSelectComponent(SelectViewType.RADIO, tr['flatpak.install.install_level.title'],
                                            options, options[0])
        form = FormComponent([picker, destination], spaces=False)
        while True:
            if not watcher.request_confirmation(tr['flatpak.file.title'], None, components=[form],
                                                confirmation_label=tr['proceed'].capitalize(),
                                                deny_label=tr['cancel'].capitalize(), window_cancel=True, min_width=460):
                raise UpgradeCancelled()
            path = Path(picker.file_path or '').expanduser().absolute()
            if path.suffix.casefold() in ('.flatpak', '.flatpakref') and path.is_file():
                break
            watcher.show_message(tr['flatpak.file.title'], tr['flatpak.file.invalid'], MessageType.WARNING)
        scope = destination.get_selected()
        if watcher.should_stop():
            raise UpgradeCancelled()
        try:
            before = {(row['ref'], row['commit']) for row in inventory(scope, False)}
            cancelled = False
            try:
                success = transaction.install_file(scope, path, watcher, tr)
            except UpgradeCancelled:
                success, cancelled = False, True
            installed = [self._map_to_model(row, True, None, internet=False)[0]
                         for row in inventory(scope, False) if (row['ref'], row['commit']) not in before]
            if cancelled and not installed:
                raise UpgradeCancelled()
            return TransactionResult(success=success, installed=installed, removed=None)
        except (OSError, subprocess.SubprocessError) as error:
            watcher.show_message(tr['flatpak.file.title'], escape(str(error)), MessageType.ERROR)
            return TransactionResult.fail()

    def pin_runtime(self, pkg, root_password, watcher):
        from dylathleen.gems.flatpak.runtimes import change_pin
        return change_pin(pkg, watcher, self.i18n, remove=False)

    def unpin_runtime(self, pkg, root_password, watcher):
        from dylathleen.gems.flatpak.runtimes import change_pin
        return change_pin(pkg, watcher, self.i18n, remove=True)

    def clean_unused(self, root_password: Optional[str], watcher: ProcessWatcher) -> bool:
        from dylathleen.gems.flatpak.cleanup import clean_unused
        return clean_unused(self.i18n, watcher)

    @staticmethod
    def _queued_update(scope, ref):
        full_ref = ref.format_ref()
        kind, _, arch, branch = full_ref.split('/')
        return FlatpakApplication(id=ref.get_name(), name=ref.get_appdata_name() or ref.get_name(),
                                  ref=full_ref, installation=scope, origin=ref.get_origin(),
                                  arch=arch, branch=branch, runtime=kind == 'runtime', partial=bool(ref.get_subpaths()),
                                  commit=ref.get_commit())

    def _installed_updates(self):
        import gi
        gi.require_version('Flatpak', '1.0')
        from gi.repository import Flatpak, GLib

        groups = {}
        for scope, constructor in (('user', Flatpak.Installation.new_user), ('system', Flatpak.Installation.new_system)):
            try:
                installation = constructor(None)
                refs = installation.list_installed_refs_for_update(None)
            except GLib.Error as error:
                self.logger.info('Could not resolve the complete Flatpak update list (%s): %s', scope, error)
                return {}
            packages = [self._queued_update(scope, ref) for ref in refs]
            if packages:
                groups[scope] = packages
        return groups

    def full_update(self, root_password: Optional[str], watcher: ProcessWatcher) -> bool:
        watcher.report_progress(Progress(Phase.PREPARING))
        groups = self._installed_updates()
        if watcher.should_stop():
            return False
        if groups:
            watcher.set_operation_queue(pkg for packages in groups.values() for pkg in packages)
            watcher.begin_items(pkg for packages in groups.values() for pkg in packages)
        # Keep the global command's dependency and unused-runtime handling,
        # including the system Flatpak helper and its existing authorization.
        success, _ = transaction.run_cli(flatpak.full_update(flatpak.get_version()), watcher)
        combined = success
        for scope, packages in groups.items():
            combined = self._upgrade_outcomes(scope, packages, success, watcher, global_update=True) and combined
        return combined

    @property
    def action_full_update(self) -> CustomSoftwareAction:
        if self._action_full_update is None:
            self._action_full_update = CustomSoftwareAction(i18n_label_key='flatpak.action.full_update',
                                                            i18n_description_key='flatpak.action.full_update.description',
                                                            i18n_status_key='flatpak.action.full_update.status',
                                                            manager=self,
                                                            requires_internet=True,
                                                            icon_path=get_icon_path(),
                                                            manager_method='full_update',
                                                            requires_root=False, cancellable=True)

        return self._action_full_update
