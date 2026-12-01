import re
import traceback
from collections import defaultdict
from typing import List, Set, Type, Optional, Tuple, Generator

from dylathleen.api.abstract.controller import SoftwareManager, SearchResult, ApplicationContext, UpgradeRequirements, \
    TransactionResult, SoftwareAction, SettingsView, SettingsController
from dylathleen.api.abstract.disk import DiskCacheLoader
from dylathleen.api.abstract.handler import ProcessWatcher, TaskManager
from dylathleen.api.abstract.model import SoftwarePackage, PackageHistory, PackageUpdate, PackageStatus
from dylathleen.api.abstract.view import SingleSelectComponent, SelectViewType, InputOption, PanelComponent, FormComponent
from dylathleen.api.exception import NoInternetException
from dylathleen.commons.boot import CreateConfigFile
from dylathleen.commons.app_launch import ApplicationLauncher, LaunchState
from dylathleen.commons.html import bold
from dylathleen.commons.system import SystemProcess, ProcessHandler, new_root_subprocess
from dylathleen.commons.view_utils import new_select, get_human_size_str
from dylathleen.gems.snap import snap, get_icon_path, snapd
from dylathleen.gems.snap.config import SnapConfigManager
from dylathleen.gems.snap.model import SnapApplication
from dylathleen.gems.snap.snapd import SnapdClient
from dylathleen.gems.snap.updates import SnapUpdateCache, revision

RE_AVAILABLE_CHANNELS = re.compile(re.compile(r'(\w+)\s+(snap install.+)'))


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
        if snap.is_installed() and snapd.is_running():
            snapd_client = SnapdClient(self.logger)
            rows = snapd_client.list_all_snaps()
            updates = self._updates(snapd_client, rows, internet_available)
            commands = defaultdict(list)
            for app in snapd_client.list_only_apps():
                commands[app['snap']].append(app)
            profiles = self.launcher.saved_profiles()
            installed = []
            for row in rows:
                pkg = self._map_to_app(row, installed=True)
                available = updates.get((pkg.name, pkg.id))
                if available:
                    pkg.update = True
                    pkg.latest_version, pkg.target_revision = available
                pkg.snap_commands = tuple(commands[pkg.name])
                choices = snap.launch_choices(pkg.name, pkg.id, pkg.snap_commands)
                pkg.app = bool(choices)
                self.launcher.populate_commands(pkg, choices, pkg.name, profiles)
                if not choices and any(command.get('daemon') for command in pkg.snap_commands):
                    pkg.launch_state = LaunchState(reason='snap.launch.services')
                installed.append(pkg)
            return SearchResult(installed, None, len(installed))
        else:
            return SearchResult([], None, 0)

    def downgrade(self, pkg: SnapApplication, root_password: Optional[str], watcher: ProcessWatcher) -> bool:
        if not snap.is_installed():
            watcher.print("'snap' seems not to be installed")
            return False
        if not snapd.is_running():
            watcher.print("'snapd' seems not to be running")
            return False

        return ProcessHandler(watcher).handle_simple(snap.downgrade_and_stream(pkg.name, root_password))[0]

    def upgrade(self, requirements: UpgradeRequirements, root_password: Optional[str], watcher: ProcessWatcher) -> SystemProcess:
        raise Exception(f"'upgrade' is not supported by {SnapManager.__class__.__name__}")

    def uninstall(self, pkg: SnapApplication, root_password: Optional[str], watcher: ProcessWatcher, disk_loader: DiskCacheLoader) -> TransactionResult:
        if snap.is_installed() and snapd.is_running():
            uninstalled = ProcessHandler(watcher).handle_simple(snap.uninstall_and_stream(pkg.name, root_password))[0]

            if uninstalled:
                return TransactionResult(success=True, installed=None, removed=[pkg])

        return TransactionResult.fail()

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
                info['installed_size']: get_human_size_str(pkg.installed_size)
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
            pkg.channel = channel
        except Exception:
            watcher.print('Aborted by user')
            return TransactionResult.fail()

        res, output = ProcessHandler(watcher).handle_simple(snap.install_and_stream(app_name=pkg.name,
                                                                                    confinement=pkg.confinement,
                                                                                    root_password=root_password,
                                                                                    channel=channel))

        if 'error:' in output:
            res = False
            if 'not available on stable' in output:
                channels = RE_AVAILABLE_CHANNELS.findall(output)

                if channels:
                    opts = [InputOption(label=c[0], value=c[1]) for c in channels]
                    channel_select = SingleSelectComponent(type_=SelectViewType.RADIO, label='', options=opts, default_option=opts[0])
                    body = f"<p>{self.i18n['snap.install.available_channels.message'].format(bold(self.i18n['stable']), bold(pkg.name))}.</p>"
                    body += f"<p>{self.i18n['snap.install.available_channels.help']}:</p>"

                    if watcher.request_confirmation(title=self.i18n['snap.install.available_channels.title'],
                                                    body=body,
                                                    components=[channel_select],
                                                    confirmation_label=self.i18n['continue'],
                                                    deny_label=self.i18n['cancel']):
                        self.logger.info(f"Installing '{pkg.name}' with the custom command '{channel_select.value}'")
                        res = ProcessHandler(watcher).handle(SystemProcess(new_root_subprocess(channel_select.value.value.split(' '), root_password=root_password)))
                        return self._gen_installation_response(success=res, pkg=pkg,
                                                               installed=installed_names, disk_loader=disk_loader)
                else:
                    self.logger.error(f"Could not find available channels in the installation output: {output}")

        return self._gen_installation_response(success=res, pkg=pkg, installed=installed_names, disk_loader=disk_loader)

    def _gen_installation_response(self, success: bool, pkg: SnapApplication, installed: Set[str], disk_loader: DiskCacheLoader):
        if success:
            try:
                current = self.read_installed(disk_loader=disk_loader).installed
            except Exception:
                traceback.print_exc()
                return TransactionResult.fail()
            primary = next((model for model in current if model.name == pkg.name), None)
            if primary:
                others = [model for model in current if model.name != pkg.name and model.name not in installed]
                return TransactionResult(True, [primary, *others], [])
        return TransactionResult.fail()

    def is_enabled(self) -> bool:
        return self.enabled

    def set_enabled(self, enabled: bool):
        self.enabled = enabled

    def can_work(self) -> Tuple[bool, Optional[str]]:
        return (True, None) if snap.is_installed() else (False, self.i18n['missing_dep'].format(dep=bold('snap')))

    def requires_root(self, action: SoftwareAction, pkg: SnapApplication) -> bool:
        return action not in (SoftwareAction.PREPARE, SoftwareAction.SEARCH)

    def refresh(self, pkg: SnapApplication, root_password: Optional[str], watcher: ProcessWatcher) -> bool:
        return ProcessHandler(watcher).handle_simple(snap.refresh_and_stream(pkg.name, root_password))[0]

    def change_channel(self, pkg: SnapApplication, root_password: Optional[str], watcher: ProcessWatcher) -> bool:
        if not self.context.internet_checker.is_available():
            raise NoInternetException()

        try:
            channel = self._request_channel_installation(pkg=pkg,
                                                         snap_config=None,
                                                         snapd_client=SnapdClient(self.logger),
                                                         watcher=watcher,
                                                         exclude_current=True)

            if not channel:
                watcher.show_message(title=self.i18n['snap.action.channel.label'],
                                     body=self.i18n['snap.action.channel.error.no_channel'])
                return False

            return ProcessHandler(watcher).handle_simple(snap.refresh_and_stream(app_name=pkg.name,
                                                                                 root_password=root_password,
                                                                                 channel=channel))[0]
        except Exception:
            return False

    def prepare(self, task_manager: TaskManager, root_password: Optional[str], internet_available: bool):
        create_config = CreateConfigFile(taskman=task_manager, configman=self.configman, i18n=self.i18n,
                                         task_icon_path=get_icon_path(), logger=self.logger)
        create_config.start()

    def _updates(self, client, installed, online):
        active = {(row['name'], row['id']): row for row in installed
                  if row.get('name') and row.get('id') and row.get('status', 'active') == 'active'}
        if not active:
            return {}
        updates = {}
        for candidate in self.update_cache.candidates(client, installed, online):
            if not isinstance(candidate, dict) or not all(isinstance(candidate.get(field), str)
                                                         for field in ('name', 'id')):
                continue
            key = candidate['name'], candidate['id']
            row = active.get(key)
            if row:
                current = revision(row.get('revision'))
                target = revision(candidate.get('revision'))
                if current and target and current != target:
                    version = candidate.get('version')
                    updates[key] = (version if isinstance(version, str) and version else row.get('version'), target)
        return updates

    def list_updates(self, internet_available: bool) -> List[PackageUpdate]:
        if not snap.is_installed() or not snapd.is_running():
            return []
        client = SnapdClient(self.logger)
        updates = self._updates(client, client.list_all_snaps(), internet_available)
        return [PackageUpdate(pkg_id=snap_id, name=name, version=version, pkg_type='Snap', revision=target)
                for (name, snap_id), (version, target) in updates.items()]

    def list_warnings(self, internet_available: bool) -> Optional[List[str]]:
        if not snapd.is_running():
            snap_bold = bold('Snap')
            return [self.i18n['snap.notification.snapd_unavailable'].format(bold('snapd'), snap_bold),
                    self.i18n['snap.notification.snap.disable'].format(snap_bold,
                                                                       bold(f"{self.i18n['settings'].capitalize()} > {self.i18n['core.config.tab.types']}"))]
        elif internet_available:
            available, output = snap.is_api_available()

            if not available:
                self.logger.warning(f'It seems Snap API is not available. Search output: {output}')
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

        app.status = PackageStatus.READY
        return app

    def is_default_enabled(self) -> bool:
        return True

    def launch(self, pkg: SnapApplication):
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
            try:
                data = [r for r in snapd_client.find_by_name(pkg.name) if r['name'] == pkg.name]
            except Exception:
                self.logger.warning(f"snapd client could not retrieve channels for '{pkg.name}'")
                return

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
                        raise Exception('aborted')
                    else:
                        return select.get_selected()
