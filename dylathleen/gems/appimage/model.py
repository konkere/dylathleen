import re
from io import StringIO
from re import Pattern
from typing import Optional, Iterable, Tuple

from dylathleen.api.abstract.model import UpdateIssue, SoftwarePackage, CustomSoftwareAction
from dylathleen.commons import resource
from dylathleen.commons.html import description_text
from dylathleen.commons.repository import repository_publisher
from dylathleen.gems.appimage import ROOT_DIR, INSTALLATION_DIR
from dylathleen.gems.appimage.catalogue import github_repository
from dylathleen.gems.appimage.sources import UpdateSource
from dylathleen.view.util.translation import I18n


class AppImage(SoftwarePackage):

    __actions_local_installation: Optional[Tuple[CustomSoftwareAction, ...]] = None
    __cached_attrs: Optional[Tuple[str, ...]] = None
    __re_many_spaces: Optional[Pattern] = None

    @classmethod
    def actions_local_installation(cls) -> Tuple[CustomSoftwareAction, ...]:
        if cls.__actions_local_installation is None:
            cls.__actions_local_installation = (CustomSoftwareAction(i18n_label_key='appimage.custom_action.manual_update',
                                                                     i18n_status_key='appimage.custom_action.manual_update.status',
                                                                     i18n_description_key='appimage.custom_action.manual_update.desc',
                                                                     manager_method='update_file',
                                                                     requires_root=False,
                                                                     icon_path=resource.get_path('img/refresh.svg', ROOT_DIR),
                                                                     requires_confirmation=False),
                                                CustomSoftwareAction('appimage.source.configure', 'appimage.source.configure',
                                                                     resource.get_path('img/refresh.svg', ROOT_DIR),
                                                                     'configure_source', requires_root=False,
                                                                     requires_confirmation=False),
                                                CustomSoftwareAction('launcher.title', 'launcher.title',
                                                                     resource.get_path('img/appimage.svg', ROOT_DIR),
                                                                     'configure_launch', requires_root=False,
                                                                     requires_confirmation=False, refresh=False))

        return cls.__actions_local_installation

    @classmethod
    def cached_attrs(cls) -> Tuple[str, ...]:
        if cls.__cached_attrs is None:
            cls.__cached_attrs = ('name', 'description', 'version', 'url_download', 'author', 'license', 'source',
                                  'icon_path', 'repository', 'imported', 'install_dir',
                                  'symlink', 'catalogue_id')

        return cls.__cached_attrs

    @classmethod
    def re_many_spaces(cls) -> Pattern:
        if cls.__re_many_spaces is None:
            cls.__re_many_spaces = re.compile(r'\s+')

        return cls.__re_many_spaces

    def __init__(self, name: str = None, description: str = None, repository: str = None, source: str = None, version: str = None,
                 url_download: str = None, url_icon: str = None, url_screenshot: str = None, license: str = None, author: str = None,
                 categories=None, icon_path: str = None, installed: bool = False,
                 url_download_latest_version: str = None, local_file_path: str = None, imported: bool = False,
                 i18n: I18n = None, install_dir: str = None, updates_ignored: bool = False,
                 symlink: str = None, manual_update: bool = False, github: str = None,
                 update_source=None, current_release=None, install_id=None, desktop_entry=None,
                 catalogue_id=None, source_page=None, manual_source=False, **kwargs):
        super(AppImage, self).__init__(id=install_id or catalogue_id or name, name=name, version=version, latest_version=version,
                                       icon_url=url_icon, license=license,
                                       description=description_text(description) if description else description,
                                       installed=installed)
        self.source = source

        self.repository = repository
        if not self.repository and isinstance(github, str) and github:
            self.repository = github if github.startswith('https://') else f'https://github.com/{github}'
        self.desktop_categories = self._desktop_categories(categories)
        self.url_download = url_download
        self.icon_path = icon_path
        self.url_screenshot = url_screenshot
        self.author = author
        self.url_download_latest_version = url_download_latest_version
        self.local_file_path = local_file_path
        self.imported = imported
        self.i18n = i18n
        self.install_dir = install_dir
        self.updates_ignored = updates_ignored
        self.symlink = symlink
        self.manual_update = manual_update  # True when the user is manually installing/upgrading an AppImage file
        self.install_id = install_id
        self.ambiguous_install_id = False
        self.catalogue_id = catalogue_id
        self.desktop_entry = desktop_entry
        self.desktop_hash = kwargs.get('desktop_hash')
        self.source_page = source_page
        self.manual_source = manual_source
        self.update_source = (update_source if isinstance(update_source, UpdateSource)
                              else UpdateSource.from_dict(update_source))
        self.current_release = current_release if isinstance(current_release, dict) else {}
        self.update_candidate = None
        self.selected_artifact = None
        self.source_problem = None
        self.desktop_description = None
        self.project_description = None

    def __repr__(self):
        return f"{self.__class__.__name__} (name={self.name}, repository={self.repository})"

    def can_be_installed(self):
        return not self.installed and bool(self.update_source or self.url_download)

    def alternative_install_action(self):
        if not self.installed and self.source_problem in {'catalogue_unsupported', 'catalogue_no_link'}:
            return CustomSoftwareAction('appimage.source.install_short', 'appimage.source.install',
                                        self.get_type_icon_path(), 'install_source', requires_root=False,
                                        requires_internet=True, requires_confirmation=False,
                                        i18n_description_key='appimage.source.install')

    def has_history(self):
        return self.installed and self.update_source is not None and self.update_source.kind == 'github_releases'

    def has_info(self):
        return self.installed if self.imported else True

    def can_be_downgraded(self):
        return self.has_history() and bool(self.current_release.get('release_id'))

    def requires_downgrade_confirmation(self):
        return False  # The manager confirms after resolving the target release.

    def get_type(self):
        return 'AppImage'

    def get_default_icon_path(self):
        return self.get_type_icon_path()

    def get_type_icon_path(self):
        return resource.get_path('img/appimage.svg', ROOT_DIR)

    def is_application(self):
        return True

    @staticmethod
    def _desktop_categories(categories):
        # Existing data.json files use "categories" for desktop menu metadata.
        values = categories.split(',') if isinstance(categories, str) else categories or ()
        names = (value.strip() for value in values if value)
        return [name for name in names if name and name.lower() != 'imported']

    def get_data_to_cache(self) -> dict:
        data = {}

        for a in self.cached_attrs():
            # Localized and repository fallbacks must never become user metadata.
            val = self.native_description if a == 'description' else getattr(self, a)
            if val:
                data[a] = val

        if self.desktop_categories:
            data['categories'] = self.desktop_categories

        if self.install_id:
            data['schema_version'] = 1
            data['install_id'] = self.install_id
        if self.desktop_hash:
            data['desktop_hash'] = self.desktop_hash
        if self.desktop_entry:
            data['desktop_entry'] = self.desktop_entry
        if self.update_source:
            data['update_source'] = self.update_source.to_dict()
        if self.current_release:
            data['current_release'] = self.current_release

        return data

    def fill_cached_data(self, data: dict):
        if data.get('categories'):
            self.desktop_categories = self._desktop_categories(data['categories'])

        for a in self.cached_attrs():
            val = data.get(a)

            if val:
                setattr(self, a, val)

    def can_be_run(self) -> bool:
        return self.installed

    @property
    def description(self):
        if self.native_description or self.desktop_description:
            return self.native_description or self.desktop_description
        if self.project_description and self.project_description[0] == self.update_source:
            return self.project_description[1]

    @description.setter
    def description(self, value):
        self.native_description = value

    def github_project(self):
        source = self.update_source
        if source and source.kind == 'github_releases' and source.channel in ('stable', 'prerelease'):
            return github_repository(source.location)

    def get_publisher(self) -> str:
        if isinstance(self.author, str) and self.author.strip():
            return self.author
        project = self.github_project()
        if project:
            return repository_publisher((f'https://github.com/{project}',))

    def get_disk_cache_path(self) -> str:
        if self.install_dir:
            return self.install_dir
        elif self.name:
            return f'{INSTALLATION_DIR}/{self.name.lower()}'

    def get_disk_icon_path(self):
        return self.icon_path

    def has_screenshots(self):
        return not self.installed and self.url_screenshot

    def get_name_tooltip(self) -> str:
        labels = [self.name]
        if self.imported:
            labels.append(self.i18n['imported'])
        if self.source_problem:
            labels.append(self.i18n[f'appimage.source.{self.source_problem}'])
        return ' · '.join(label for label in labels if label)

    @property
    def update_issue(self):
        if self.installed and self.source_problem:
            return {'source_missing': UpdateIssue.NO_SOURCE, 'source_pinned': UpdateIssue.PINNED,
                    'source_unversioned': UpdateIssue.NO_VALIDATOR, 'source_review': UpdateIssue.REVIEW,
                    'source_republished': UpdateIssue.REVIEW,
                    'source_publisher_changed': UpdateIssue.REVIEW}.get(self.source_problem, UpdateIssue.ERROR)

    def get_update_check_message(self) -> Optional[str]:
        if self.source_problem:
            return self.i18n[f'appimage.source.{self.source_problem}']

    def get_update_check_label(self) -> Optional[str]:
        if self.source_problem:
            return self.i18n['appimage.source.check_status' if self.installed else 'appimage.source.unavailable_status']

    def get_custom_actions(self) -> Optional[Iterable[CustomSoftwareAction]]:
        if self.installed:
            actions = self.actions_local_installation()
            if self.update_source:
                return (*actions, CustomSoftwareAction('appimage.source.choose_release', 'appimage.source.choose_release',
                                                       self.get_type_icon_path(), 'install_release',
                                                       requires_root=False, requires_confirmation=False,
                                                       requires_internet=True))
            return actions

    def supports_ignored_updates(self) -> bool:
        return self.installed and (self.update_source is not None or not self.imported)

    def is_update_ignored(self) -> bool:
        return self.updates_ignored

    def get_icon_identity(self):
        if self.install_id and not self.ambiguous_install_id:
            return self.install_id,

    def get_view_identity(self) -> tuple | None:
        if self.install_id:
            return 'installation', self.install_id
        if self.install_dir:
            return 'directory', self.install_dir
        if self.catalogue_id:
            return 'catalogue', self.catalogue_id

    def __eq__(self, other):
        if isinstance(other, AppImage):
            return (self.id, self.installed, self.install_dir, self.local_file_path) == (
                other.id, other.installed, other.install_dir, other.local_file_path)

    def get_clean_name(self) -> Optional[str]:
        if self.name:
            return self.re_many_spaces().sub('-', self.name.lower().strip())

    def to_desktop_entry(self) -> str:
        de = StringIO()
        de.write("[Desktop Entry]\nType=Application\nName={}\n".format(self.name))

        if self.description:
            de.write("Comment={}\n".format(self.description.replace('\n', ' ')))

        if self.install_dir and self.local_file_path:
            de.write('Exec="{}/{}"\n'.format(self.install_dir, self.local_file_path.split('/')[-1]))

        if self.icon_path:
            de.write('Icon={}\n'.format(self.icon_path))

        if self.desktop_categories:
            de.write('Categories={};\n'.format(';'.join(self.desktop_categories)))

        de.write('Terminal=false')
        de.seek(0)
        return de.read()
