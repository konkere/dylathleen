from typing import Optional, Set, Iterable

from dylathleen.api.abstract.model import SoftwarePackage, CustomSoftwareAction, PackageUpdate
from dylathleen.commons import resource
from dylathleen.commons.app_launch import LaunchablePackage
from dylathleen.gems.snap import ROOT_DIR, snap
from dylathleen.gems.snap.icons import SnapIcons


class SnapApplication(LaunchablePackage, SoftwarePackage):
    launch_command_selection = True
    snap_commands = ()

    change_channel_action = CustomSoftwareAction(i18n_status_key='snap.action.channel.status',
                                                 i18n_label_key='snap.action.channel.label',
                                                 i18n_description_key='snap.action.channel.desc',
                                                 icon_path=resource.get_path('img/refresh.svg', ROOT_DIR),
                                                 manager_method='change_channel',
                                                 requires_root=True,
                                                 requires_confirmation=False,
                                                 cancellable=True)

    def __init__(self, id: str = None, name: str = None, version: str = None, latest_version: str = None,
                 description: str = None, publisher: str = None, rev: str = None, notes: str = None,
                 confinement: str = None, verified_publisher: bool = False,
                 screenshots: Optional[Set[str]] = None,
                 license: Optional[str] = None,
                 installed: bool = False,
                 icon_url: Optional[str] = None,
                 download_size: Optional[int] = None,
                 developer: Optional[str] = None,
                 contact: Optional[str] = None,
                 tracking: Optional[str] = None,
                 app_type: Optional[str] = None,
                 channel: Optional[str] = None,
                 app: bool = False,
                 installed_size: Optional[int] = None):
        super(SnapApplication, self).__init__(id=id, name=name, version=version,
                                              latest_version=latest_version, description=description,
                                              license=license, installed=installed, icon_url=icon_url)
        self.publisher = publisher
        self.rev = rev
        self.target_revision = None
        self.updates_ignored = False
        self.notes = notes
        self.confinement = confinement
        self.verified_publisher = verified_publisher
        self.screenshots = screenshots
        self.download_size = download_size
        self.developer = developer
        self.contact = contact
        self.tracking = tracking
        self.type = app_type
        self.channel = channel
        self.app = app
        self.installed_size = installed_size
        self.install_date = None

    def get_icon_identity(self):
        if self.supports_disk_cache():
            if self.id:
                return self.name, 'store', self.id
            if self.install_date:
                return self.name, 'local', self.install_date

    def supports_disk_cache(self):
        return self.installed and bool(snap.INSTANCE.fullmatch(self.name or ''))

    def get_local_icons(self):
        if self.supports_disk_cache():
            command = self.launch_state.command
            return SnapIcons(self.name, self.rev, self.icon_url == f'/v2/icons/{self.name}/icon',
                             command.selector if command else '', command.desktop if command else '')

    def has_history(self):
        return False

    def has_info(self):
        return True

    def can_be_downgraded(self):
        return self.installed

    def supports_ignored_updates(self):
        return self.installed

    def is_update_ignored(self):
        return self.updates_ignored

    def update_version_label(self, i18n):
        if self.target_revision and self.latest_version == self.version:
            build = i18n['snap.update.revisions'].format(self.rev, self.target_revision)
            return f'{self.version or "?"} · {build}'

    def get_type(self):
        return 'snap'

    def as_update(self):
        return PackageUpdate(self.id, self.latest_version, 'Snap', self.name, revision=self.target_revision)

    def get_default_icon_path(self):
        return resource.get_path('img/snap.svg', ROOT_DIR)

    def get_type_icon_path(self):
        return self.get_default_icon_path()

    def is_application(self) -> bool:
        if self.installed:
            return self.app
        else:
            return self.type == 'app'

    def get_disk_cache_path(self):
        return f'{super(SnapApplication, self).get_disk_cache_path()}/installed/{self.name}'

    def is_trustable(self) -> bool:
        return self.verified_publisher

    def get_data_to_cache(self):
        return {}

    def fill_cached_data(self, data: dict):
        # Snap metadata comes from snapd. The disk cache only stores icons.
        pass

    def get_publisher(self):
        return self.publisher

    def get_custom_actions(self) -> Optional[Iterable[CustomSoftwareAction]]:
        if self.installed:
            if self.launch_choices:
                return (self.configure_launch_action(), self.change_channel_action)
            return (self.change_channel_action,)

    def has_screenshots(self) -> bool:
        return not self.installed and self.screenshots

    def get_view_identity(self) -> tuple | None:
        # snapd's name distinguishes local instances sharing the same store ID.
        return (self.name,) if self.name else None

    def __eq__(self, other):
        if isinstance(other, SnapApplication):
            return self.name == other.name
