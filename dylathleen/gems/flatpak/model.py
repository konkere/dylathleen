import hashlib
import json
from typing import Tuple

from dylathleen.api.abstract.model import SoftwarePackage, PackageStatus, CustomSoftwareAction, PackageUpdate
from dylathleen.commons import resource
from dylathleen.commons.application_names import metadata_name
from dylathleen.commons.command_launcher import LauncherError
from dylathleen.gems.flatpak import ROOT_DIR, VERSION_1_2
from dylathleen.gems.flatpak.icons import FlatpakIcons
from dylathleen.gems.flatpak.launchers import FlatpakTarget
from dylathleen.view.util.translation import I18n


class FlatpakApplication(SoftwarePackage):

    def __init__(self, id: str = None, name: str = None, version: str = None, latest_version: str = None,
                 description: str = None, branch: str = None, arch: str = None, origin: str = None,
                 runtime: bool = False, ref: str = None, commit: str = None, installation: str = None,
                 i18n: I18n = None, partial: bool = False, updates_ignored: bool = False, installed: bool = False,
                 update: bool = False, update_component: bool = False, target_commit: str = None,
                 required_runtime=None, pin_rules=None, runtime_apps=None, extension_parents=None,
                 dependencies=None, dependents=None, update_issue=None):
        super(FlatpakApplication, self).__init__(id=id, name=name, version=version, latest_version=latest_version,
                                                 description=description, installed=installed, update=update)
        self.ref = ref
        self.update_issue = update_issue
        self.branch = branch
        self.arch = arch
        self.origin = origin
        self.local_developer = None
        self.developer_name = None
        self.runtime = runtime
        self.required_runtime = required_runtime
        self.pin_rules = pin_rules
        self.runtime_apps = runtime_apps
        self.extension_parents = extension_parents or []
        self.dependencies = dependencies
        self.dependents = dependents
        self.commit = commit
        self.target_commit = target_commit
        self.partial = partial
        self.installation = installation if installation else 'system'
        self.i18n = i18n
        self.base_id = None
        self.base_ref = None
        self.updates_ignored = updates_ignored
        self.update_component = update_component  # if it is a new app/runtime that has come as an update

    def pin_action(self):
        if self.installed and self.runtime and self.pin_rules is not None:
            key = 'flatpak.pin.remove' if self.pin_rules else 'flatpak.pin.add'
            return CustomSoftwareAction(key, key, self.get_type_icon_path(),
                                        'unpin_runtime' if self.pin_rules else 'pin_runtime',
                                        requires_root=False, requires_confirmation=False)

    def get_custom_actions(self):
        action = self.pin_action()
        if action:
            return [action]
        if self.can_be_run() and self.arch and self.branch:
            return [CustomSoftwareAction('launcher.title', 'launcher.title',
                                         self.get_type_icon_path(), 'configure_launch', requires_root=False,
                                         requires_confirmation=False, refresh=False)]
        return []

    def is_incomplete(self):
        return self.description is None and self.icon_url

    def has_history(self) -> bool:
        return not self.partial and not self.update_component and self.installed and self.ref

    def has_info(self):
        return bool(self.id)

    def can_be_downgraded(self):
        return not self.partial and not self.update_component and self.installed and self.ref

    def get_type(self):
        return 'flatpak'

    def as_update(self):
        return PackageUpdate(f'{self.id}:{self.branch}:{self.installation}', self.latest_version, 'Flatpak', self.name)

    def get_default_icon_path(self):
        return resource.get_path('img/flatpak.svg', ROOT_DIR)

    def get_type_icon_path(self):
        return self.get_default_icon_path()

    def is_application(self):
        return not self.runtime and not self.partial and not self.update_component

    def get_cache_key(self):
        # The former ID-only directory cannot be attributed to one installation.
        identity = json.dumps((self.get_view_identity(), self.commit)).encode()
        return hashlib.sha256(identity).hexdigest()

    def get_icon_identity(self):
        try:
            return FlatpakTarget.for_package(self).key, self.origin or ''
        except LauncherError:
            return None

    def get_disk_cache_path(self):
        return f'{super().get_disk_cache_path()}/deployments/{self.get_cache_key()}'

    def get_local_icons(self):
        if self.installed and self.is_application():
            try:
                return FlatpakIcons(FlatpakTarget.for_package(self), self.origin, self.commit)
            except LauncherError:
                return None

    def get_data_to_cache(self):
        if not self.update_component:
            data = {
                'description': self.description,
                'icon_url': self.icon_url,
                'name': self.name
            }
            # Only cache the API fallback. The deployment's localized name is
            # resolved in the current UI language each time.
            if self.origin == 'flathub' and self.is_application():
                data['developer_name'] = self.developer_name
            return data

    def fill_cached_data(self, data: dict):
        if not isinstance(data, dict):
            return
        for attr in ('description', 'icon_url', 'name'):
            if isinstance(data.get(attr), str) and data[attr] and not getattr(self, attr):
                setattr(self, attr, data[attr])
        if self.origin == 'flathub' and self.is_application() and not self.developer_name:
            self.developer_name = metadata_name(data.get('developer_name'))

    def update_version_label(self, i18n):
        installed = self.version or '?'
        target = self.latest_version
        if target and target == self.version and self.commit and self.target_commit and self.target_commit != self.commit:
            return f"{installed} · {i18n['flatpak.update.build']} ({self.commit} → {self.target_commit})"
        return f"{installed} → {target or i18n['flatpak.update.unknown']}"

    def can_be_run(self) -> bool:
        return self.installed and not self.runtime and not self.partial and not self.update_component

    def get_publisher(self):
        if self.is_application():
            return self.local_developer or self.developer_name

    def gen_partial(self, partial_id: str) -> "FlatpakApplication":
        partial = FlatpakApplication()
        partial.partial = True
        partial.id = partial_id
        partial.base_id = self.id
        partial.installation = self.installation
        partial.origin = self.origin
        partial.branch = self.branch
        partial.i18n = self.i18n
        partial.arch = self.arch
        partial.name = self.name
        partial.version = self.version
        partial.latest_version = self.latest_version
        partial.installed = self.installed
        partial.runtime = True

        if self.ref:
            partial.base_ref = self.ref
            partial.ref = '/'.join((partial_id, *self.ref.split('/')[1:]))
            partial.status = PackageStatus.READY
            partial.name += ' ({})'.format(partial_id.split('.')[-1])

        return partial

    def get_name_tooltip(self) -> str:
        if self.installed and self.installation and self.i18n is not None:
            return '{} ({})'.format(self.name, self.i18n['flatpak.info.installation.{}'.format(self.installation.lower().strip())])

        return self.name

    def supports_ignored_updates(self) -> bool:
        return self.installed

    def is_update_ignored(self) -> bool:
        return self.updates_ignored

    def get_update_ignore_key(self) -> str:
        return '{}:{}:{}'.format(self.installation, self.id, self.branch)

    def get_view_identity(self) -> tuple | None:
        if self.id:
            return (self.id, self.installation, self.branch, self.arch, self.origin,
                    self.runtime, self.partial, self.update_component, self.base_id)

    def __eq__(self, other):
        if isinstance(other, FlatpakApplication):
            return self.id == other.id and self.installation == other.installation and self.branch == other.branch \
                and self.arch == other.arch and self.origin == other.origin and self.runtime == other.runtime and self.partial == other.partial and \
                self.update_component == other.update_component

    def __hash__(self) -> int:
        hash_sum = 0
        for attr in ('id', 'installation', 'branch', 'arch', 'origin', 'runtime', 'partial', 'update_component'):
            hash_sum += hash(getattr(self, attr))

        return hash_sum

    def get_disk_icon_path(self) -> str:
        if not self.runtime:
            return super(FlatpakApplication, self).get_disk_icon_path()

    def get_update_id(self, flatpak_version: Tuple[str, ...]) -> str:
        if flatpak_version >= VERSION_1_2:
            return f'{self.id}/{self.branch}/{self.installation}/{self.origin}'
        else:
            return f'{self.installation}/{self.ref}'

    def can_be_installed(self) -> bool:
        return not self.update_component and not self.installed

    def can_be_updated(self) -> bool:
        return self.update_component or super(FlatpakApplication, self).can_be_updated()

    def can_be_uninstalled(self) -> bool:
        return not self.update_component and super(FlatpakApplication, self).can_be_uninstalled()

    def update_ref(self):
        if self.id and self.arch and self.branch:
            self.ref = f'{self.id}/{self.arch}/{self.branch}'

    def is_trustable(self) -> bool:
        return False

    def __repr__(self) -> str:
        return f'Flatpak (id={self.id}, branch={self.branch}, origin={self.origin}, installation={self.installation},' \
               f' partial={self.partial}, update_component={self.update_component})'

    def __str__(self):
        return self.__repr__()
