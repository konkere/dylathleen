import os
import pwd
from pathlib import Path

from dylathleen.api.abstract.model import CustomSoftwareAction, SoftwarePackage, UpdateIssue
from dylathleen.commons.app_launch import LaunchablePackage
from dylathleen.commons.desktop_icons import DesktopIcons, selected_icon
from dylathleen.commons.desktop_entry import DesktopEntry, localized_value
from dylathleen.commons.repository import repository_publisher
from dylathleen.gems.bin.icons import ReleaseIcon
from dylathleen.gems.bin.registry import BinError, expanded_path
from dylathleen.gems.bin.releases import Repository

ICON = str(Path(__file__).with_name('resources') / 'img' / 'bin.svg')


class BinApplication(LaunchablePackage, SoftwarePackage):
    def __init__(self, key, entry, system, i18n):
        self.system = system
        self.entry = entry
        self.key = key
        self.scope = 'system' if system else 'user'
        try:
            root_home = pwd.getpwuid(0).pw_dir
            path = key.replace('$HOME/', f'{root_home}/', 1).replace('${HOME}/', f'{root_home}/', 1) if system else key
            self.path = path if system else str(expanded_path(path))
        except BinError:
            self.path = key
        self.source = entry.get('url') or ''
        self.pinned = bool(entry.get('pinned'))
        self.update_error = None
        self.i18n = i18n
        self.scope_label = i18n[f'bin.scope.{self.scope}']
        self.description_pending = False
        version = entry.get('version')
        super().__init__(id=f'{self.scope}:{key}', name=Path(self.path).name, version=version,
                         latest_version=version, installed=True)
        for key in ('description', 'summary'):
            value = entry.get(key)
            if isinstance(value, str) and value.strip() and value.strip() not in (self.name, self.scope_label):
                self.description = value.strip()
                break

    def use_desktop_description(self):
        if self.description or len(self.launch_choices) != 1:
            return
        _, command = self.launch_choices[0]
        if command.desktop and command.icon is not None:
            fields = DesktopEntry.fields(Path(command.desktop))
            if fields:
                self.description = localized_value(fields, 'Comment', getattr(self.i18n, 'current_key', None)).strip()

    def get_type(self):
        return 'bin'

    def get_type_icon_path(self):
        return ICON

    def get_default_icon_path(self):
        return ICON

    def has_info(self):
        return True

    def has_history(self):
        return False

    def can_be_downgraded(self):
        return False

    def is_application(self):
        return True

    def get_icon_identity(self):
        # A different repository can reuse the same command path.
        if isinstance(self.source, str) and self.source:
            try:
                return self.scope, self.key, *Repository.parse(self.source, existing=True)
            except (BinError, ValueError):
                return None

    def get_local_icons(self):
        name = selected_icon(self)
        if name:
            return DesktopIcons(name)

    def get_icon_repository(self):
        if self.installed:
            return ReleaseIcon.for_entry(self.scope, self.key, self.entry)

    def supports_disk_cache(self):
        return False

    def get_disk_cache_path(self):
        return None

    def get_data_to_cache(self):
        return {}

    def fill_cached_data(self, data):
        pass

    def get_publisher(self):
        return repository_publisher((self.source,), self.entry.get('provider'))

    def get_name_tooltip(self):
        labels = [self.scope_label]
        if self.pinned:
            labels.append(self.i18n['bin.pinned'])
        if self.update_error is not None:
            labels.append(self.i18n['bin.check_failed'])
        return f"{self.name} ({' · '.join(labels)})\n{self.path}"

    @property
    def update_issue(self):
        if self.pinned:
            return UpdateIssue.PINNED
        if self.update_error is not None:
            return UpdateIssue.ERROR

    def get_update_check_message(self):
        return self.update_error

    def get_update_tip(self):
        return self.update_error

    def get_custom_actions(self):
        verb = 'unpin' if self.pinned else 'pin'
        key = f'bin.action.{verb}'
        return (self.configure_launch_action(),
                CustomSoftwareAction(key, key, ICON, verb, requires_root=False, requires_confirmation=False))

    def executable(self):
        return os.path.isabs(self.path) and os.path.isfile(self.path) and os.access(self.path, os.X_OK)
