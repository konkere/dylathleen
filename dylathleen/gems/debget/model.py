from pathlib import Path

from dylathleen.api.abstract.model import CustomSoftwareAction, SoftwarePackage
from dylathleen.commons.app_launch import LaunchablePackage
from dylathleen.commons.desktop_icons import DesktopIcons, selected_icon
from dylathleen.commons.repository import FORGES, repository_publisher

ICON = str(Path(__file__).with_name('resources') / 'img' / 'debget.svg')


class DebGetApplication(LaunchablePackage, SoftwarePackage):
    def __init__(self, name, recipe, state, registered_method, available, actions, compatible=True):
        self.update_unverified = False
        self.recipe = recipe
        self.deb_name = name
        self.architecture = None
        self.registered_method = registered_method
        self.method = registered_method or (recipe.method if recipe else None)
        self.state = state[1] if state else ''
        self.actions = actions
        self.compatible = compatible
        version = state[0] if state else None
        fields = recipe.fields if recipe else {}
        super().__init__(id=name, name=fields.get('PRETTY_NAME') or name, version=version,
                         description=fields.get('SUMMARY', ''), latest_version=available or version,
                         installed=self.state == 'installed', update=self.state == 'installed' and available is not None)

    def get_type(self):
        return 'debget'

    def get_default_icon_path(self):
        return ICON

    def get_type_icon_path(self):
        return ICON

    def has_info(self):
        return True

    def has_history(self):
        return False

    def is_application(self):
        return True

    def get_icon_identity(self):
        if self.deb_name and self.architecture:
            return self.deb_name, self.architecture

    def can_be_downgraded(self):
        return False

    def can_be_uninstalled(self):
        return self.registered_method is not None and self.installed

    def can_be_installed(self):
        return self.recipe is not None and not self.recipe.deprecated and self.compatible and not self.installed

    def get_local_icons(self):
        name = selected_icon(self)
        if name:
            return DesktopIcons(name)

    def supports_disk_cache(self):
        return False

    def get_disk_cache_path(self):
        return None

    def get_data_to_cache(self):
        return {}

    def fill_cached_data(self, data):
        pass

    def get_publisher(self):
        fallback = self.method if self.method in FORGES.values() else None
        if self.recipe:
            fields = self.recipe.fields
            apt_source = fields.get('APT_REPO_URL', '').partition(' ')[0]
            sources = (self.recipe.release_repository, fields.get('WEBSITE'), fields.get('URL'), apt_source)
            return repository_publisher(sources, fallback)
        return fallback

    def get_custom_actions(self):
        if self.installed:
            yield self.configure_launch_action()
        if self.recipe:
            yield self.actions['resolve']
        if self.registered_method and self.recipe:
            yield self.actions['reinstall']
            yield self.actions['purge']
            if self.registered_method in {'apt', 'ppa'} and self.installed:
                yield self.actions['upgrade_one']


def action(name, online=False, refresh=True):
    key = 'debget.action.' + name
    return CustomSoftwareAction(key, key, ICON, name, requires_root=False, requires_internet=online,
                                requires_confirmation=False, refresh=refresh, cancellable=name == 'bulk_upgrade')
