import json
import os
import platform
import re
import shlex
import shutil
import sqlite3
import stat
from collections import Counter
from contextlib import contextmanager
from copy import copy
from dataclasses import replace
from hashlib import sha256
from html import escape
from uuid import uuid4
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Set, Type, List, Tuple, Optional, Iterable, Generator

from dylathleen.api.abstract.context import ApplicationContext
from dylathleen.api.abstract.controller import SoftwareManager, InventoryState, SearchResult, UpgradeRequirements, UpgradeRequirement, \
    TransactionResult, SoftwareAction, SettingsView, SettingsController
from dylathleen.api.abstract.disk import DiskCacheLoader
from dylathleen.api.abstract.handler import ProcessWatcher, TaskManager
from dylathleen.api.abstract.model import SoftwarePackage, PackageHistory, PackageUpdate, CustomSoftwareAction
from dylathleen.api.abstract.view import MessageType, FormComponent, TextInputComponent, PanelComponent, \
    FileChooserComponent, ViewObserver, InputOption, SingleSelectComponent, SelectViewType
from dylathleen.api.paths import DESKTOP_ENTRIES_DIR
from dylathleen.api.progress import Outcome, Phase, Progress, StopMode
from dylathleen.commons.app_launch import start_application
from dylathleen.commons.command_launcher import LauncherError
from dylathleen.commons.desktop_entry import DesktopEntry, desktop_argv, localized_value
from dylathleen.commons.launcher_settings import LauncherSettings
from dylathleen.commons.installed_files import InstalledFiles
from dylathleen.commons.html import bold
from dylathleen.commons.icons import confined_file
from dylathleen.commons.update_schedule import version_cache_seconds
from dylathleen.commons.system import ProcessHandler, SimpleProcess
from dylathleen.gems.appimage import appdir, artifact, installation, menu, replacement, tracking, INSTALLATION_DIR, SYMLINKS_DIR, \
    UPDATES_IGNORED_FILE, util, get_default_manual_installation_file_dir, \
    APPIMAGE_CACHE_DIR, get_icon_path
from dylathleen.gems.appimage.catalogue import AppImageHub, CatalogueIndex, github_repository
from dylathleen.gems.appimage.sources import GithubReleases, HttpsSource, SourceResolvers, UpdateSource, \
    asset_mask, checksum, github_tag, github_update_release, matching_assets, write_json
from dylathleen.gems.appimage.transport import SourceError, https_url
from dylathleen.gems.appimage.config import AppImageConfigManager
from dylathleen.gems.appimage.launchers import AppImageTarget
from dylathleen.gems.appimage.model import AppImage
from dylathleen.gems.appimage.worker import CatalogueUpdater, SymlinksVerifier

RE_APPIMAGE_NAME = re.compile(r'(.+)\.appimage', flags=re.IGNORECASE)


class ManualInstallationFileObserver(ViewObserver):

    def __init__(self, name: Optional[TextInputComponent], version: TextInputComponent):
        self.name = name
        self.version = version

    def on_change(self, file_path: str):
        if file_path:
            name_found = RE_APPIMAGE_NAME.findall(file_path.split('/')[-1])

            if name_found:
                name_split = name_found[0].split('-')

                if self.name:
                    self.name.set_value(name_split[0].strip())

                if len(name_split) > 1:
                    self.version.set_value(name_split[1].strip())
        else:
            if self.name:
                self.name.set_value(None)

            self.version.set_value(None)


class AppImageManager(SoftwareManager, SettingsController):

    def __init__(self, context: ApplicationContext):
        super(AppImageManager, self).__init__(context=context)
        self.i18n = context.i18n
        self.api_cache = context.cache_factory.new()
        context.disk_loader_factory.map(AppImage, self.api_cache)
        self.enabled = True
        self.http_client = context.http_client
        self.logger = context.logger
        self.file_downloader = context.file_downloader
        self.configman = AppImageConfigManager()
        self._custom_actions: Optional[Iterable[CustomSoftwareAction]] = None
        self._action_self_install: Optional[CustomSoftwareAction] = None
        self._app_repository: Optional[str] = None
        self.catalogue = CatalogueIndex(Path(APPIMAGE_CACHE_DIR) / 'catalogue.sqlite')
        self.catalogue_adapter = AppImageHub()
        self.resolvers = SourceResolvers((GithubReleases(Path(APPIMAGE_CACHE_DIR) / 'releases', version_cache_seconds), HttpsSource()))

    def _root(self):
        return self.configman.installation_root(INSTALLATION_DIR)

    def _installation_lock(self):
        return installation.locked_root(self.configman, INSTALLATION_DIR, DESKTOP_ENTRIES_DIR)

    def _current_installation(self, pkg, root):
        live = Path(pkg.get_disk_cache_path())
        if live.parent != root:
            moved = root / live.name
            data_path = moved / 'data.json'
            if (live.name.startswith('.') or moved.is_symlink() or data_path.is_symlink()
                    or json.loads(data_path.read_text()).get('install_id') !=
                    installation.installation_id(live / 'data.json', pkg.install_id)):
                raise ValueError(f'AppImage installation changed: {live}')
            pkg.install_dir = str(moved)
            if pkg.icon_path and Path(pkg.icon_path).is_relative_to(live):
                pkg.icon_path = str(moved / Path(pkg.icon_path).relative_to(live))
                pkg.icon_url = pkg.icon_path
            live = moved
        if live.is_symlink() or live.name.startswith('.'):
            raise ValueError(f'Unexpected AppImage installation path: {live}')
        return live

    def supports_offline_search(self):
        return True

    def _report_source_error(self, watcher, error):
        watcher.print(str(error))
        watcher.show_message(self.i18n['error'].capitalize(), escape(str(error)), MessageType.ERROR)

    def _source_label(self, status):
        return self.i18n[f'appimage.source.{status or "source_unavailable"}']

    def _select(self, label, options, default=None):
        options = [InputOption(label, value) for label, value in options]
        selected = next((option for option in options if option.value == default), options[0])
        return SingleSelectComponent(SelectViewType.COMBO, self.i18n[label], options, selected, max_width=560)

    def _source_form(self, watcher, source=None, with_name=False, default_name=''):
        kinds = [('GitHub Releases', 'github_releases'), ('HTTPS', 'https')]
        if not with_name:
            kinds.append((self.i18n['appimage.source.manual'], 'manual'))
        kind = self._select('appimage.source.type', kinds, source.kind if source else
                            ('github_releases' if with_name else 'manual'))
        address = TextInputComponent(self.i18n['appimage.source.address'], value=source.location if source else '',
                                     min_width=320)
        channel = self._select('appimage.source.channel', [(self.i18n['appimage.source.stable'], 'stable'),
                                                           (self.i18n['appimage.source.prerelease'], 'prerelease')],
                               source.channel if source else 'stable')
        selector = TextInputComponent(self.i18n['appimage.source.selector'], value=source.asset_glob if source else '',
                                      tooltip=self.i18n['appimage.source.selector.help'], min_width=320)
        keyring = TextInputComponent(self.i18n['appimage.source.keyring'], value=source.keyring if source else '')
        digest = TextInputComponent('SHA-256 (HTTPS)', value=source.expected_sha256 if source else '')
        signature = TextInputComponent(self.i18n['appimage.source.signature'], value=source.signature_url if source else '')
        name = TextInputComponent(self.i18n['name'].capitalize(), value=default_name)
        fields = [name] if with_name else []
        fields.extend((kind, address, channel, selector, digest, keyring, signature))
        title = self.i18n['appimage.source.install' if with_name else 'appimage.source.configure']
        if not watcher.request_confirmation(title=title, body=self.i18n['appimage.source.form.help'],
                                            components=[FormComponent(fields, spaces=False)], min_width=540):
            return None
        text = (address.get_value() or '').strip()
        trust = (keyring.get_value() or '').strip() or None
        kind_value = kind.get_selected()
        if trust and (not Path(trust).expanduser().is_file() or not shutil.which('gpgv')):
            raise SourceError(self.i18n['appimage.source.keyring_invalid'])
        if kind_value == 'manual':
            return None, None
        if kind_value == 'github_releases':
            slug = github_repository(text)
            if not slug or github_tag(text):
                raise SourceError(self.i18n['appimage.source.github_invalid'])
            previous_id = source.repository_id if source and source.kind == kind_value and source.location == slug else None
            result = UpdateSource(kind_value, slug, channel.get_selected(),
                                  (selector.get_value() or '').strip() or None, previous_id, keyring=trust)
        else:
            https_url(text)
            raw = (digest.get_value() or '').strip()
            expected = checksum(raw)
            if raw and not expected:
                raise SourceError(self.i18n['appimage.source.sha_invalid'])
            signature_url = (signature.get_value() or '').strip() or None
            if signature_url:
                https_url(signature_url)
            if bool(trust) != bool(signature_url):
                raise SourceError(self.i18n['appimage.source.signature_keyring'])
            result = UpdateSource(kind_value, text, expected_sha256=expected, keyring=trust,
                                  signature_url=signature_url)
        return result, (name.get_value() or '').strip()

    def _choose_artifact(self, source, watcher, history=False, reselect=False, target=None, result=None,
                         downgrade_from=None):
        if result is None:
            watcher.print(self.i18n['appimage.operation.resolving'])
            result = self.resolvers.releases(source, online=self.context.is_internet_available(), history=history)
        if not result.fresh:
            raise SourceError(self._source_label(result.problem))
        canonical = result.canonical_repository or source.location
        if source.kind == 'github_releases':
            source = replace(source, repository_id=result.repository_id,
                             location=source.location if source.repository_id is not None else canonical)
        selector = replace(source, asset_glob=None) if reselect else source
        matches = [(target, matching_assets(target, selector))] if target else list(
            tracking.matching_releases(selector, result))
        if not matches:
            raise SourceError(self._source_label('source_review'))
        release, assets = matches[0]
        if history and len(matches) > 1:
            version = self._select('appimage.source.version', [
                (candidate.tag or candidate.id, (candidate, candidates)) for candidate, candidates in matches])
            if not watcher.request_confirmation(title=self.i18n['appimage.source.choose_release'],
                                                body=escape(source.location), components=[FormComponent([version])]):
                return None
            release, assets = version.get_selected()
        if len(assets) > 16:
            raise SourceError(self.i18n['appimage.source.too_many_assets'])
        options = []
        for candidate in assets:
            if source.kind == 'github_releases':
                try:
                    artifact.probe_x86_64(candidate)
                except SourceError:
                    continue
            options.append((f'{candidate.name} · {release.tag or "AppImage"} · x86-64', candidate))
        if not options:
            raise SourceError(self._source_label('source_asset_unavailable'))
        select = self._select('appimage.source.artifact', options)
        location = (f'https://github.com/{canonical}' if source.kind == 'github_releases' else source.location)
        body = f'{escape(location)}<br>{escape(self.i18n["appimage.source.review"])}'
        if downgrade_from is not None:
            body = f'{self._downgrade_summary(downgrade_from, release.tag)}<br>{body}'
        if not watcher.request_confirmation(title=self.i18n['appimage.source.review_title'], body=body,
                                            components=[FormComponent([select])], min_width=540):
            return None
        candidate = select.get_selected()
        if source.kind == 'github_releases' and (reselect or not source.asset_glob):
            source = replace(source, asset_glob=asset_mask(candidate.name, release.tag))
        return source, release, candidate

    def _set_artifact(self, pkg, source, release, selected):
        pkg.update_source = source
        pkg.selected_artifact = selected
        pkg.current_release = tracking.select_current(source, release, selected)
        pkg.version = pkg.latest_version = release.tag or pkg.version
        pkg.url_download = selected.url
        pkg.source_problem = None

    def install_source(self, root_password, watcher, pkg=None):
        try:
            values = self._source_form(watcher, with_name=True, default_name=pkg.name if pkg else '')
            if values is None:
                return False
            source, name = values
            selected = self._choose_artifact(source, watcher, history=True)
            if not selected:
                return False
            source, release, selected_artifact = selected
            installation = AppImage(name=name or (source.location.rsplit('/', 1)[-1] if source.kind == 'github_releases'
                                                    else selected_artifact.name.removesuffix('.AppImage')),
                                    repository='https://github.com/' + source.location if source.kind == 'github_releases' else None,
                                    catalogue_id=pkg.catalogue_id if pkg else None,
                                    description=pkg.native_description if pkg else None,
                                    author=pkg.author if pkg else None, i18n=self.i18n)
            self._set_artifact(installation, source, release, selected_artifact)
            return self._install(installation, watcher).success
        except (SourceError, OSError, ValueError) as error:
            self._report_source_error(watcher, error)
            return False

    def configure_source(self, pkg, root_password, watcher):
        try:
            values = self._source_form(watcher, source=pkg.update_source or tracking.legacy_source(pkg))
            if values is None:
                return False
            source, _ = values
            if source and source.kind == 'github_releases':
                result = self.resolvers.releases(source, online=self.context.is_internet_available(), force=True)
                if not result.fresh:
                    raise SourceError(self._source_label(result.problem))
                canonical = result.canonical_repository
                if canonical and canonical != source.location and source.repository_id is None:
                    message = self.i18n['appimage.source.confirm_repository_move'].format(
                        old=source.location, new=canonical)
                    if not watcher.request_confirmation(title=self.i18n['appimage.source.configure'],
                                                        body=escape(message)):
                        return False
                    source = replace(source, location=canonical)
                source = replace(source, repository_id=result.repository_id)
            expected_source = pkg.update_source.to_dict() if pkg.update_source else None
            with self._installation_lock() as root:
                path = self._current_installation(pkg, root) / 'data.json'
                data = json.loads(path.read_text())
                if (path.is_symlink() or data.get('version') != pkg.version
                        or data.get('update_source') != expected_source
                        or (data.get('current_release') or {}) != pkg.current_release):
                    raise SourceError(self.i18n['appimage.source.changed'])
                if source:
                    data['update_source'] = source.to_dict()
                else:
                    data.pop('update_source', None)
                data.update(install_id=pkg.install_id or uuid4().hex, schema_version=1)
                if not source:
                    # Explicit manual choice prevents a later legacy auto-adoption.
                    data['manual_source'] = True
                else:
                    data.pop('manual_source', None)
                write_json(path, data)
            pkg.update_source = source
            pkg.update_candidate = None
            pkg.update = False
            self._fill_description(pkg, read_cache=True)
            return True
        except (SourceError, OSError, ValueError) as error:
            self._report_source_error(watcher, error)
            return False

    def install_release(self, pkg, root_password, watcher):
        try:
            selected = self._choose_artifact(pkg.update_source, watcher, history=True, reselect=True)
            if not selected:
                return False
            candidate = copy(pkg)
            self._set_artifact(candidate, *selected)
            return self._replace_version(pkg, candidate, watcher)
        except (SourceError, OSError, ValueError) as error:
            self._report_source_error(watcher, error)
            return False

    def _adopt_legacy_source(self, pkg, path, previous):
        source = tracking.legacy_source(pkg)
        if not source or previous.get('manual_source') or previous.get('update_source'):
            return
        for channel in ('stable', 'prerelease'):
            candidate = replace(source, channel=channel)
            result = self.resolvers.releases(candidate, online=True, history=True)
            if not result.fresh:
                return
            found = next(((release, asset) for release, assets in tracking.matching_releases(candidate, result)
                          for asset in assets if tracking.same_legacy_artifact(pkg.url_download, asset)), None)
            if found is None:
                continue
            candidate = replace(candidate, repository_id=result.repository_id)
            current = tracking.select_current(candidate, *found)
            with self._installation_lock() as root:
                if path.parent.parent != root or path.is_symlink() or json.loads(path.read_text()) != previous:
                    return
                write_json(path, {**previous, 'update_source': candidate.to_dict(), 'current_release': current,
                                  'install_id': pkg.install_id, 'schema_version': 1})
            pkg.update_source = candidate
            pkg.current_release = current
            return

    def _check_updates(self, pkg, online):
        source = pkg.update_source
        if not source:
            has_legacy_evidence = not (pkg.imported or pkg.manual_source) and (pkg.repository or pkg.url_download)
            pkg.source_problem = 'source_review' if has_legacy_evidence else 'source_missing'
            return
        if source.kind == 'https' and source.expected_sha256:
            pkg.source_problem = 'source_pinned'
            return
        if online is None:
            return
        result = self.resolvers.releases(source, online=online, for_update=True)
        if result.description and source.kind == 'github_releases':
            pkg.project_description = source, result.description
        if not result.fresh:
            pkg.source_problem = ('source_invalid' if result.problem == 'source_missing'
                                  else result.problem or 'source_unavailable')
            return
        if result.problem == 'source_unversioned':
            pkg.source_problem = result.problem
            return
        if not tracking.same_origin(pkg.current_release, source):
            pkg.source_problem = 'source_current_unknown'
            return
        if source.kind == 'github_releases':
            release = github_update_release(result.releases)
            if release is None:
                pkg.source_problem = 'source_no_appimage'
                return
            if release.assets_incomplete:
                pkg.source_problem = 'source_invalid_response'
                return
        elif result.releases:
            release = result.releases[0]
        else:
            pkg.source_problem = 'source_review'
            return
        assets = matching_assets(release, source)
        if len(assets) != 1:
            pkg.source_problem = 'source_review'
            return
        new = assets[0]
        current = pkg.current_release
        if tracking.current_matches(current, release, new):
            if new.sha256 and current.get('sha256') and new.sha256 != current['sha256']:
                pkg.source_problem = 'source_republished'
            return
        if source.kind == 'https':
            if not current.get('artifact_id') or not new.id:
                pkg.source_problem = 'source_unversioned'
                return
        elif current.get('tag') == release.tag:
            pkg.source_problem = 'source_republished'
            return
        elif tracking.old_version_is_newer(current, release):
            pkg.source_problem = 'source_current_unknown'
            return
        elif not tracking.newer_release(current, release):
            pkg.source_problem = 'source_current_unknown'
            return
        pkg.update = True
        pkg.latest_version = release.tag or pkg.version or self.i18n['unknown']
        pkg.url_download_latest_version = new.url
        pkg.update_candidate = source, release, new


    def install_file(self, root_password: Optional[str], watcher: ProcessWatcher) -> bool:
        max_width = 350
        file_chooser = FileChooserComponent(label=self.i18n['file'].capitalize(),
                                            allowed_extensions={'AppImage', '*'},
                                            search_path=get_default_manual_installation_file_dir(),
                                            max_width=max_width)
        input_name = TextInputComponent(label=self.i18n['name'].capitalize(), max_width=max_width)
        input_version = TextInputComponent(label=self.i18n['version'].capitalize(), max_width=max_width)
        file_chooser.observers.append(ManualInstallationFileObserver(input_name, input_version))

        input_description = TextInputComponent(label=self.i18n['description'].capitalize(), max_width=max_width)

        form = FormComponent(label='', components=[file_chooser, input_name, input_version, input_description],
                             spaces=False)

        while True:
            if watcher.request_confirmation(title=self.i18n['appimage.custom_action.install_file.details'], body=None,
                                            components=[form],
                                            confirmation_label=self.i18n['proceed'].capitalize(),
                                            deny_label=self.i18n['cancel'].capitalize(),
                                            min_height=100, max_width=max_width + 150):
                if not file_chooser.file_path or not os.path.isfile(file_chooser.file_path):
                    watcher.request_confirmation(title=self.i18n['error'].capitalize(),
                                                 body=self.i18n['appimage.custom_action.install_file.invalid_file'],
                                                 deny_button=False)
                elif not input_name.get_value() or not input_name.get_value().strip():
                    watcher.request_confirmation(title=self.i18n['error'].capitalize(),
                                                 body=self.i18n['appimage.custom_action.install_file.invalid_name'],
                                                 deny_button=False)
                else:
                    break
            else:
                return False

        appim = AppImage(i18n=self.i18n, imported=True, manual_update=True)
        appim.name = input_name.get_value().strip()
        appim.local_file_path = file_chooser.file_path
        appim.version = input_version.get_value()
        appim.latest_version = input_version.get_value()
        appim.description = input_description.get_value()
        return self.install(root_password=root_password, pkg=appim, disk_loader=None, watcher=watcher).success

    def update_file(self, pkg: AppImage, root_password: Optional[str], watcher: ProcessWatcher):
        max_width = 350
        file_chooser = FileChooserComponent(label=self.i18n['file'].capitalize(),
                                            allowed_extensions={'AppImage', '*'},
                                            search_path=get_default_manual_installation_file_dir(),
                                            max_width=max_width)
        input_version = TextInputComponent(label=self.i18n['version'].capitalize(), max_width=max_width)
        file_chooser.observers.append(ManualInstallationFileObserver(None, input_version))

        while True:
            if watcher.request_confirmation(title=self.i18n['appimage.custom_action.manual_update.details'], body=None,
                                            components=[FormComponent(label='', components=[file_chooser, input_version], spaces=False)],
                                            confirmation_label=self.i18n['proceed'].capitalize(),
                                            deny_label=self.i18n['cancel'].capitalize(),
                                            min_height=100, max_width=max_width + 150):

                if not file_chooser.file_path or not os.path.isfile(file_chooser.file_path):
                    watcher.request_confirmation(title=self.i18n['error'].capitalize(),
                                                 body=self.i18n['appimage.custom_action.install_file.invalid_file'],
                                                 deny_button=False)
                else:
                    break
            else:
                return False

        candidate = copy(pkg)
        candidate.version = candidate.latest_version = input_version.get_value()
        candidate.manual_update = True
        candidate.local_file_path = file_chooser.file_path
        candidate.selected_artifact = None
        candidate.current_release = {}
        return self._replace_version(pkg, candidate, watcher)

    def search(self, words: str, disk_loader: DiskCacheLoader, limit: int = -1) -> SearchResult:
        needle = words.casefold()
        installed = [pkg for pkg in self.read_installed(None).installed
                     if needle in pkg.name.casefold() or needle in (pkg.description or '').casefold()]
        identities = {(pkg.name.casefold(), pkg.update_source.location) for pkg in installed
                      if pkg.update_source and pkg.update_source.kind == 'github_releases'}
        catalogue_ids = {pkg.catalogue_id for pkg in installed if pkg.catalogue_id}
        found = []
        for entry in self.catalogue.search(words, -1):
            if entry.entry_id in catalogue_ids or (entry.name.casefold(), entry.repository) in identities:
                continue
            source = UpdateSource('github_releases', entry.repository) if entry.repository else None
            pkg = AppImage(name=entry.name, description=entry.description, url_icon=entry.icon,
                           url_screenshot=entry.screenshot, repository=(
                               f'https://github.com/{entry.repository}' if entry.repository else None),
                           author=entry.author, license=entry.license, update_source=source,
                           source_page=entry.page, catalogue_id=entry.entry_id, i18n=self.i18n)
            if not source:
                pkg.source_problem = 'catalogue_unsupported' if entry.page else 'catalogue_no_link'
            found.append(pkg)
        if limit > 0:
            installed = installed[:limit]
            found = found[:max(0, limit - len(installed))]
        return SearchResult(installed, found, len(installed) + len(found))

    def _desktop_description(self, pkg):
        try:
            desktop = Path(self._gen_desktop_entry_path(pkg))
            if desktop.is_symlink() or not (fields := DesktopEntry.fields(desktop)):
                return
            argv = desktop_argv(fields.get('Exec', ''), pkg.name, '', desktop)
            if argv[0] == str(installation.installed_image(Path(pkg.install_dir), None)):
                return localized_value(fields, 'Comment', getattr(self.i18n, 'current_key', None)).strip()
        except (OSError, ValueError, TypeError, SourceError):
            return

    def _fill_description(self, pkg, *, read_cache=False):
        if read_cache:
            pkg.project_description = None
        if pkg.native_description:
            return
        pkg.desktop_description = self._desktop_description(pkg)
        if read_cache and not pkg.desktop_description and pkg.github_project():
            summary = self.resolvers.cached_description(pkg.update_source)
            if isinstance(summary, str) and summary:
                pkg.project_description = pkg.update_source, summary

    def read_installed(self, disk_loader: Optional[DiskCacheLoader], limit: int = -1, only_apps: bool = False,
                       pkg_types: Optional[Set[Type[SoftwarePackage]]] = None,
                       internet_available: Optional[bool] = None) -> SearchResult:
        installed = []
        complete = True
        with self._installation_lock() as root:
            ignored = self._read_ignored_updates()
            for path in sorted(root.glob('*/data.json')):
                if path.parent.is_symlink() or path.is_symlink() or path.parent.name.startswith('.'):
                    continue
                try:
                    data = json.loads(path.read_text())
                    if not isinstance(data.get('name'), str) or not data['name'].strip():
                        raise ValueError('Missing AppImage name')
                    pkg = AppImage(installed=True, i18n=self.i18n, **data)
                    if pkg.install_id and not isinstance(pkg.install_id, str):
                        raise ValueError('Invalid AppImage installation ID')
                    pkg.install_dir = str(path.parent)
                    pkg.install_id = pkg.id = installation.installation_id(path, pkg.install_id)
                    pkg.icon_url = pkg.icon_path
                    pkg.updates_ignored = pkg.name in ignored or f'id:{pkg.install_id}' in ignored
                    installed.append((pkg, path, data))
                except (OSError, ValueError, TypeError, AttributeError):
                    complete = False
                    self.logger.warning('Could not read AppImage metadata at %s', path)
        # A filter or page limit must not make a duplicated manifest ID appear unique.
        counts = Counter(pkg.install_id for pkg, _, _ in installed)
        if limit > 0:
            installed = installed[:limit]
        for pkg, path, data in installed:
            pkg.ambiguous_install_id = counts[pkg.install_id] > 1
            if data.get('update_source') is not None and not pkg.update_source and not pkg.updates_ignored:
                pkg.source_problem = 'source_invalid'
                self._fill_description(pkg)
                continue
            if not pkg.update_source and internet_available and not pkg.updates_ignored:
                try:
                    self._adopt_legacy_source(pkg, path, data)
                except (OSError, ValueError):
                    self.logger.warning('Could not save the update source of %s', pkg.name)
            if not pkg.updates_ignored:
                self._check_updates(pkg, internet_available)
            self._fill_description(pkg, read_cache=pkg.updates_ignored or internet_available is None)
        packages = [pkg for pkg, _, _ in installed]
        state = InventoryState.UNCHECKED
        if not complete:
            state = InventoryState.INCOMPLETE
        elif internet_available and not any(p.update_issue and p.update_issue.failed for p in packages):
            state = InventoryState.CHECKED
        return SearchResult(packages, [], len(packages), inventory_state=state)

    def _downgrade_summary(self, current, target):
        return escape(self.i18n['appimage.downgrade.versions'].format(current=current, target=target))

    def downgrade(self, pkg: AppImage, root_password: Optional[str], watcher: ProcessWatcher) -> bool:
        source = pkg.update_source
        if not tracking.same_origin(pkg.current_release, source):
            self._report_source_error(watcher, self._source_label('source_current_unknown'))
            return False
        watcher.print(self.i18n['appimage.operation.resolving'])
        result = self.resolvers.releases(source, online=self.context.is_internet_available(), history=True)
        if not result.fresh:
            self._report_source_error(watcher, self._source_label(result.problem))
            return False
        current_version = pkg.version or pkg.current_release.get('tag') or '?'
        found_current = False
        for release, assets in tracking.matching_releases(replace(source, asset_glob=None), result):
            if found_current:
                compatible = matching_assets(release, source)
                if len(compatible) == 1:
                    if not watcher.request_confirmation(
                            title=self.i18n['manage_window.apps_table.row.actions.downgrade'],
                            body=self._downgrade_summary(current_version, release.tag)):
                        return False
                    selected = source, release, compatible[0]
                else:
                    try:
                        selected = self._choose_artifact(source, watcher, reselect=True, target=release, result=result,
                                                         downgrade_from=current_version)
                    except (SourceError, OSError, ValueError) as error:
                        self._report_source_error(watcher, error)
                        return False
                    if not selected:
                        return False
                candidate = copy(pkg)
                self._set_artifact(candidate, *selected)
                return self._replace_version(pkg, candidate, watcher)
            found_current = any(tracking.current_matches(pkg.current_release, release, asset) for asset in assets)
        self._report_source_error(watcher, self._source_label('source_current_unknown' if not found_current
                                                            else 'source_no_older_release'))
        return False

    def upgrade(self, requirements: UpgradeRequirements, root_password: Optional[str], watcher: ProcessWatcher) -> bool:
        ok = True
        for req in requirements.to_upgrade:
            if watcher.should_stop():
                return False
            pkg = req.pkg
            watcher.begin_items((pkg,))
            if not pkg.update_candidate:
                self._report_source_error(watcher, self._source_label('source_current_unknown'))
                watcher.finish_items((pkg,), Outcome.SKIPPED)
                ok = False
                continue
            watcher.change_status(f"{self.i18n['manage_window.status.upgrading']} {pkg.name} ({pkg.version})...")
            candidate = copy(pkg)
            self._set_artifact(candidate, *pkg.update_candidate)
            updated = self._replace_version(pkg, candidate, watcher)
            watcher.finish_items((pkg,), Outcome.SUCCESS if updated else
                                 Outcome.CANCELLED if watcher.should_stop() else Outcome.FAILED)
            ok = updated and ok
        watcher.change_substatus('')
        return ok

    def _replace_version(self, pkg: AppImage, candidate: AppImage, watcher: ProcessWatcher) -> bool:
        try:
            desktop = Path(self._gen_desktop_entry_path(pkg))
            with self._installation_lock() as root:
                live = self._current_installation(pkg, root)
                metadata = live / 'data.json'
                if metadata.is_symlink():
                    raise ValueError(f'Unexpected AppImage metadata: {metadata}')
                previous = json.loads(metadata.read_text())
                if (previous.get('name') != pkg.name or previous.get('version') != pkg.version
                        or previous.get('update_source') != (pkg.update_source.to_dict() if pkg.update_source else None)
                        or (previous.get('current_release') or {}) != pkg.current_release):
                    raise ValueError(f'Installed version of {pkg.name} changed. Refresh the package list.')

                candidate.install_dir = str(live)
                candidate.icon_path = previous.get('icon_path')
                candidate.symlink = previous.get('symlink')
                if candidate.symlink and not os.path.lexists(candidate.symlink):
                    candidate.symlink = None
                image = installation.installed_image(live, candidate.symlink)
                with replacement.staging(root, DESKTOP_ENTRIES_DIR) as work:
                    self._prepare_image(candidate, work, image, watcher)
                    contents = self._stage_integration(work, image, desktop, candidate)
                    candidate.update = False
                    candidate.manual_update = False
                    candidate.local_file_path = None
                    data = work / 'data.json'
                    candidate.update_candidate = None
                    candidate.source_problem = None
                    metadata_fields = {**previous, **candidate.get_data_to_cache()}
                    if not candidate.icon_path:
                        metadata_fields.pop('icon_path', None)
                    if not candidate.current_release:
                        metadata_fields.pop('current_release', None)
                    if not candidate.symlink:
                        metadata_fields.pop('symlink', None)
                    data.write_text(json.dumps(metadata_fields))
                    if watcher.should_stop():
                        return False
                    contents[metadata] = data
                    watcher.report_progress(Progress(Phase.APPLYING, pkg.name, stop_mode=StopMode.AFTER_CURRENT))
                    binding = menu.linked(pkg, desktop, image)
                    replacement.publish(work, image, desktop, contents, binding=binding)
                pkg.__dict__.update(vars(candidate))
                self._fill_description(pkg, read_cache=True)
                watcher.print(self.i18n['appimage.operation.completed'])
                return True
        except artifact.Cancelled as error:
            watcher.print(str(error))
            return False
        except Exception as error:
            self.logger.exception('Could not replace %s', pkg.name)
            self._report_source_error(watcher, error)
            return False
        finally:
            watcher.change_substatus('')

    def _prepare_image(self, candidate, work, image, watcher):
        staged = work / 'image'
        if candidate.manual_update and candidate.local_file_path:
            source = Path(candidate.local_file_path)
            if not source.is_file():
                raise SourceError(self.i18n['appimage.custom_action.install_file.invalid_file'])
            watcher.report_progress(Progress(Phase.PREPARING, candidate.name))
            shutil.copyfile(source, staged)
        elif candidate.selected_artifact:
            artifact.download(staged, candidate.selected_artifact, watcher, candidate.name)
        else:
            raise SourceError(self.i18n['appimage.download.no_url'].format(app=candidate.name))

        keyring = candidate.update_source.keyring if candidate.update_source and not candidate.manual_update else None
        watcher.print(self.i18n['appimage.operation.verifying'])
        digest = artifact.verify(staged, candidate.selected_artifact, keyring, watcher, candidate.name)
        if candidate.current_release:
            candidate.current_release = {**candidate.current_release, 'sha256': digest, 'size': staged.stat().st_size}
        staged.chmod(((image.stat().st_mode & 0o777) if image.exists() else 0o644) | 0o111)
        extracting = self.i18n['appimage.install.extract'].format(candidate.name)
        watcher.report_progress(Progress(Phase.EXTRACTING, candidate.name))
        watcher.print(extracting)
        process = SimpleProcess([str(staged), '--appimage-extract'], cwd=str(work))
        with process.instance.stdout:
            extracted, output = ProcessHandler(watcher).handle_simple(process)
        if not extracted or 'Error: Failed to register AppImage in AppImageLauncherFS' in output:
            raise SourceError(self.i18n['appimage.source.extraction_failed'])

    def _stage_integration(self, work, image, desktop, candidate):
        extracted = work / 'squashfs-root'
        if not extracted.is_dir() or extracted.is_symlink():
            raise ValueError('Missing extracted AppImage directory')
        extracted = extracted.resolve()
        app_run = confined_file(extracted / 'AppRun', extracted)
        if not app_run or not os.access(app_run, os.X_OK):
            raise ValueError('Missing or invalid AppRun in extracted AppImage')
        entry = appdir.launcher(extracted, candidate.name, image)
        content = entry.content

        contents = {}
        icon = appdir.application_icon(extracted, entry.desktop, entry.icon)
        if icon:
            data, extension = icon
            target = image.parent / f'logo.{extension}'
            source = work / target.name
            with source.open('xb') as staged:
                staged.write(data)
            candidate.icon_path = str(target)
            contents[target] = source
        elif not appdir.usable_previous_icon(image.parent, candidate.icon_path):
            candidate.icon_path = None
        if candidate.icon_path or '/' in entry.icon:
            # Keep action-specific icons intact. Localized entries and field
            # codes are preserved by editing only the main section's Icon key.
            parts = re.split(r'(?=^\[)', content, flags=re.M)
            for index, section in enumerate(parts):
                if section.startswith('[Desktop Entry]'):
                    section = re.sub(r'^[ \t]*Icon[ \t]*=.*\n?', '', section, flags=re.M)
                    if candidate.icon_path:
                        section = section.rstrip('\n') + f'\nIcon={util.desktop_string(candidate.icon_path)}\n'
                    parts[index] = section
                    break
            content = ''.join(parts)
        candidate.icon_url = candidate.icon_path
        candidate.desktop_hash = sha256(content.encode()).hexdigest()
        launcher = work / 'launcher.desktop'
        with launcher.open('x', encoding='utf-8') as staged:
            staged.write(content)
        contents[desktop] = launcher
        return contents

    def uninstall(self, pkg: AppImage, root_password: Optional[str], watcher: ProcessWatcher, disk_loader: DiskCacheLoader = None) -> TransactionResult:
        try:
            with self._installation_lock() as root:
                return self._uninstall(pkg, watcher, root)
        except (OSError, ValueError, SourceError, RuntimeError) as error:
            self._report_source_error(watcher, error)
            return TransactionResult.fail()

    def _uninstall(self, pkg, watcher, root) -> TransactionResult:
        try:
            watcher.report_progress(Progress(Phase.APPLYING, pkg.name, stop_mode=StopMode.AFTER_CURRENT))
            live = self._current_installation(pkg, root)
            desktop = Path(self._gen_desktop_entry_path(pkg))
            link = Path(pkg.symlink) if pkg.symlink else None
            owned_link = link and link.is_symlink() and link.resolve().parent == live.resolve()
            if live.is_dir():
                if os.path.lexists(desktop):
                    before = desktop.lstat()
                    image = installation.installed_image(live, link if owned_link else None)
                    if not menu.linked(pkg, desktop, image):
                        installation.desktop_contents(desktop.read_text(), desktop, live, live, image)
                    current = desktop.lstat()
                    if not os.path.samestat(before, current) or before.st_ctime_ns != current.st_ctime_ns:
                        raise ValueError(f'AppImage desktop entry changed: {desktop}')
                    desktop.unlink()
                shutil.rmtree(live)
                self._set_update_ignored(pkg, False)
            if owned_link:
                link.unlink()
            identifier = installation.installation_id(live / 'data.json', pkg.install_id)
            try:
                LauncherSettings(self.i18n).cleanup(AppImageTarget(identifier), watcher)
            except LauncherError:
                pass
            return TransactionResult(success=True, installed=None, removed=[pkg])
        except (OSError, SourceError, RuntimeError) as error:
            self._report_source_error(watcher, error)
            return TransactionResult.fail()

    def get_managed_types(self) -> Set[Type[SoftwarePackage]]:
        return {AppImage}

    def clean_cache_for(self, pkg: AppImage):
        pass

    def get_info(self, pkg: AppImage) -> dict:
        data = pkg.get_data_to_cache()
        if pkg.description:
            data['description'] = pkg.description
        if publisher := pkg.get_publisher():
            data['author'] = publisher
        for key in ('categories', 'update_source', 'current_release', 'schema_version', 'install_id', 'desktop_entry',
                    'desktop_hash', 'catalogue_id'):
            data.pop(key, None)
        if pkg.source_page:
            data['source_page'] = pkg.source_page
        if pkg.update_source:
            data['update_source'] = pkg.update_source.location
            if pkg.update_source.kind == 'github_releases':
                data['update_channel'] = self.i18n[f'appimage.source.{pkg.update_source.channel}']
        if pkg.source_problem:
            data['source_status' if pkg.installed else 'installation_status'] = self._source_label(pkg.source_problem)
        if pkg.installed:
            directory = pkg.get_disk_cache_path()
            launcher = self._launch_path(pkg)
            data['app_files'] = InstalledFiles.collect(directory, launcher, pkg.symlink,
                                                       self._gen_desktop_entry_path(pkg), pkg.icon_path)
            if launcher:
                data['launch_command'] = shlex.quote(launcher)
            if pkg.symlink and not os.path.islink(pkg.symlink):
                data.pop('symlink', None)
            if pkg.current_release.get('size'):
                data['size'] = pkg.current_release['size']
        if not data.get('license'):
            data['license'] = self.i18n['unknown'].lower()
        return data

    def get_history(self, pkg: AppImage) -> PackageHistory:
        source = pkg.update_source
        result = self.resolvers.releases(source, online=self.context.is_internet_available(), history=True)
        entries = []
        status = -1
        for release, assets in tracking.matching_releases(source, result):
            matches = any(tracking.current_matches(pkg.current_release, release, asset) for asset in assets)
            if matches and tracking.same_origin(pkg.current_release, source):
                status = len(entries)
            entries.append({'0_version': release.tag + (f' ({self._source_label(result.problem)})' if not result.fresh else ''),
                            '1_published_at': release.published_at or '', '2_url_download': '\n'.join(a.url for a in assets)})
        return PackageHistory(pkg, entries, status)

    def install(self, pkg: AppImage, root_password: Optional[str], disk_loader: Optional[DiskCacheLoader],
                watcher: ProcessWatcher) -> TransactionResult:
        if not pkg.manual_update and not pkg.selected_artifact:
            try:
                if not pkg.update_source:
                    raise SourceError(self._source_label(pkg.source_problem or 'source_missing'))
                choice = self._choose_artifact(pkg.update_source, watcher)
                if not choice:
                    return TransactionResult.fail()
                self._set_artifact(pkg, *choice)
            except (SourceError, OSError, ValueError) as error:
                self._report_source_error(watcher, error)
                return TransactionResult.fail()
        return self._install(pkg, watcher)

    def _install(self, pkg: AppImage, watcher: ProcessWatcher) -> TransactionResult:
        if not pkg.name or not pkg.name.strip():
            return TransactionResult.fail()
        clean_name = re.sub(r'[^\w.-]+', '-', pkg.name.casefold()).strip('.-')[:140] or 'appimage'
        desktop_dir = Path(DESKTOP_ENTRIES_DIR)
        pkg.install_id = uuid4().hex
        try:
            with self._installation_lock() as root:
                out = root / clean_name
                counter = 0
                while os.path.lexists(out) or os.path.lexists(desktop_dir / f'dylathleen_appimage_{out.name}.desktop'):
                    counter += 1
                    out = root / f'{clean_name}-{counter}'
                pkg.install_dir = str(out)
                pkg.desktop_entry = f'dylathleen_appimage_{out.name}.desktop'
                desktop = Path(self._gen_desktop_entry_path(pkg))
                image = out / f'{clean_name}.AppImage'
                out.mkdir(mode=0o755)
                try:
                    with replacement.staging(root, desktop_dir) as work:
                        self._prepare_image(pkg, work, image, watcher)
                        candidate = copy(pkg)
                        files = self._stage_integration(work, image, desktop, candidate)
                        metadata = work / 'data.json'
                        metadata.write_text(json.dumps(candidate.get_data_to_cache()))
                        if watcher.should_stop():
                            raise artifact.Cancelled(self.i18n['cancel'].capitalize())
                        watcher.report_progress(Progress(Phase.APPLYING, pkg.name, stop_mode=StopMode.AFTER_CURRENT))
                        current_ignored = self._read_ignored_updates()
                        specific = self._resolve_legacy_ignore(pkg.name, current_ignored)
                        if specific != current_ignored:
                            self._write_ignored_updates(specific)
                        replacement.publish(work, image, desktop, {**files, out / 'data.json': metadata})
                        pkg.icon_path, pkg.icon_url = candidate.icon_path, candidate.icon_url
                        pkg.desktop_hash = candidate.desktop_hash
                finally:
                    if not image.exists() and out.is_dir() and not any(out.iterdir()):
                        out.rmdir()
                pkg.id = pkg.install_id
                pkg.installed = True
                pkg.manual_update = False
                pkg.local_file_path = None
                try:
                    SymlinksVerifier.create_symlink(pkg, str(image), self.logger, watcher)
                    if pkg.symlink:
                        write_json(out / 'data.json', pkg.get_data_to_cache())
                except OSError:
                    self.logger.warning('Could not save the AppImage command link for %s', pkg.name)
                self._fill_description(pkg, read_cache=True)
                watcher.print(self.i18n['appimage.operation.completed'])
                return TransactionResult(success=True, installed=[pkg], removed=[])
        except artifact.Cancelled as error:
            watcher.print(str(error))
            return TransactionResult.fail()
        except (OSError, ValueError, SourceError) as error:
            self._report_source_error(watcher, error)
            return TransactionResult.fail()

    def _gen_desktop_entry_path(self, app: AppImage) -> str:
        filename = app.desktop_entry or f'dylathleen_appimage_{app.get_clean_name()}.desktop'
        if Path(filename).name != filename or not filename.startswith('dylathleen_appimage_') or not filename.endswith('.desktop'):
            raise SourceError('Invalid AppImage desktop entry path')
        return str(Path(DESKTOP_ENTRIES_DIR) / filename)

    def is_enabled(self) -> bool:
        return self.enabled

    def set_enabled(self, enabled: bool):
        self.enabled = enabled

    def can_work(self) -> Tuple[bool, Optional[str]]:
        if platform.machine().lower() not in ('x86_64', 'amd64'):
            return False, self.i18n['message.requires_architecture'].format(arch=bold('x86_64'))

        return True, None

    def requires_root(self, action: SoftwareAction, pkg: AppImage) -> bool:
        return False

    def prepare(self, task_manager: TaskManager, root_password: Optional[str], internet_available: bool):
        SymlinksVerifier(taskman=task_manager, i18n=self.i18n, logger=self.logger,
                         locked_root=self._installation_lock).start()
        if internet_available:
            CatalogueUpdater(self.catalogue, self.catalogue_adapter, self.i18n, self.logger, task_manager).start()

    def list_updates(self, internet_available: bool) -> List[PackageUpdate]:
        installed = self._checked_packages(self.read_installed(None, internet_available=internet_available))
        return [PackageUpdate(pkg_id=pkg.id, pkg_type='AppImage', version=pkg.latest_version, name=pkg.name)
                for pkg in installed if pkg.update and not pkg.updates_ignored]

    def list_warnings(self, internet_available: bool) -> List[str]:
        if internet_available and not self.catalogue.snapshot_info(self.catalogue_adapter.id):
            return [self.i18n['appimage.warning.catalogue_unavailable']]
        return []

    def is_default_enabled(self) -> bool:
        return True

    def _launch_path(self, pkg: AppImage):
        directory = pkg.get_disk_cache_path()
        if directory and os.path.isdir(directory):
            if pkg.symlink:
                try:
                    return str(installation.installed_image(Path(directory), pkg.symlink))
                except (OSError, RuntimeError, ValueError):
                    pass  # Older installations can have a stale command symlink.
            return util.find_appimage_file(directory)

    def launch(self, pkg: AppImage):
        with self._installation_lock() as root:
            self._current_installation(pkg, root)
            path = self._launch_path(pkg)
            if not path:
                raise FileNotFoundError(self.i18n['launch.image_missing'].format(pkg.name))
            start_application([path])

    def configure_launch(self, pkg, root_password, watcher):
        if not pkg.can_be_run():
            return False
        settings = LauncherSettings(self.i18n)
        try:
            target = AppImageTarget(installation.installation_id(Path(pkg.get_disk_data_path()), pkg.install_id),
                                    pkg.name or 'appimage')
        except LauncherError as error:
            settings.error(watcher, error)
            return False

        @contextmanager
        def verify_installed():
            with self._installation_lock() as root:
                target.executable(root)
                yield

        return settings.configure(target, watcher, save_guard=verify_installed)

    def cache_to_disk(self, pkg: SoftwarePackage, icon_bytes: Optional[bytes], only_icon: bool):
        # Installation and version replacement own the manifest and extracted icon.
        # A delayed GUI cache write must not overwrite committed metadata.
        pass

    def get_screenshots(self, pkg: AppImage) -> Generator[str, None, None]:
        if pkg.url_screenshot:
            yield pkg.url_screenshot

    def get_settings(self) -> Generator[SettingsView, None, None]:
        root = self._root()
        field = TextInputComponent(label=self.i18n['appimage.info.install_dir'], value=str(root),
                                   tooltip=self.i18n['appimage.config.installation_dir.tip'],
                                   id_='installation_dir', min_width=360, directory=True)
        yield SettingsView(self, PanelComponent([FormComponent([field])]),
                           save_callback=lambda component, watcher: self.save_settings(component, watcher, root))

    def _move_plan(self, source, target):
        entries, changes, paths = [], [], set()
        for metadata in sorted(source.glob('*/data.json')):
            live = metadata.parent
            if live.name.startswith('.') or live.is_symlink() or metadata.is_symlink():
                continue
            data = json.loads(metadata.read_text())
            if not isinstance(data.get('name'), str) or not data['name'].strip():
                raise ValueError(f'Invalid AppImage metadata: {metadata}')
            pkg = AppImage(installed=True, **data)
            final = target / live.name
            link = Path(pkg.symlink) if pkg.symlink else None
            if link and (not link.is_absolute() or link.parent.resolve() != Path(SYMLINKS_DIR).resolve()):
                raise ValueError(f'Unexpected AppImage command link: {link}')
            link_target = installation.integration_value(link, True) if link else None
            image = installation.installed_image(live, link if link_target is not None else None)
            desktop = Path(self._gen_desktop_entry_path(pkg))
            binding = menu.linked(pkg, desktop, image)
            if os.path.lexists(desktop):
                before = installation.integration_value(desktop, False)
                marks = {}
                if binding:
                    new, old_mark, new_mark, stock = menu.move(binding, desktop, live, final, image)
                    marks = {'old_mark': old_mark, 'new_mark': new_mark}
                else:
                    stock = new = installation.desktop_contents(before, desktop, live, final, image)
                data['desktop_hash'] = sha256(stock.encode()).hexdigest()
                changes.append({'path': str(desktop), 'old': before, 'new': new, 'symlink': False,
                                'mode': stat.S_IMODE(desktop.stat().st_mode), **marks})
            if link:
                if link_target is not None or link.parent.is_dir():
                    changes.append({'path': str(link), 'old': link_target,
                                    'new': str(final / image.name), 'symlink': True})
                else:
                    data.pop('symlink', None)
            for path in (desktop, Path(pkg.symlink) if pkg.symlink else None):
                if path is not None:
                    if path in paths:
                        raise ValueError(f'AppImage installations share an integration file: {path}')
                    paths.add(path)
            icon = Path(pkg.icon_path) if pkg.icon_path else None
            if icon and icon.is_relative_to(live):
                data['icon_path'] = str(final / icon.relative_to(live))
            data.update(install_id=installation.installation_id(metadata, pkg.install_id), install_dir=str(final))
            entries.append({'name': live.name, 'metadata': data})
        return entries, changes

    def save_settings(self, component: PanelComponent, watcher=None, expected_root=None) -> Tuple[bool, Optional[List[str]]]:
        field = component.get_component_by_idx(0, FormComponent).get_component('installation_dir', TextInputComponent)
        try:
            with installation.configuration_lock(self.configman.file_path) as journal:
                source = self._root()
                value = field.get_value().strip()
                if value == str(source) and (expected_root is None or expected_root == source):
                    return True, None
                if expected_root is not None and source != expected_root:
                    raise ValueError(self.i18n['appimage.config.installation_dir.changed'])
                target = installation.destination(value)
                if target == source.resolve():
                    return True, None
                protected = (DESKTOP_ENTRIES_DIR, SYMLINKS_DIR, Path(self.configman.file_path).parent, APPIMAGE_CACHE_DIR)
                for path in protected:
                    folder = Path(path).resolve()
                    if target.is_relative_to(folder):
                        raise installation.DestinationError('protected', target, protected=folder)
                with replacement.installation_lock(source, DESKTOP_ENTRIES_DIR):
                    installation.recover(journal, source)
                    entries, changes = self._move_plan(source, target)
                    config = self.configman.get_config()
                    config['installation_dir'] = str(target)
                    config.pop('database', None)
                    installation.move(source, target, journal, entries, changes,
                                      lambda: self.configman.save_config(config),
                                      watcher.should_stop if watcher else lambda: False)
            return True, None
        except installation.DestinationError as error:
            return False, [escape(self.i18n[error.key].format(**error.details))]
        except (OSError, ValueError, RuntimeError, SourceError, TypeError, AttributeError) as error:
            return False, [escape(str(error))]

    def gen_custom_actions(self) -> Generator[CustomSoftwareAction, None, None]:
        if self._custom_actions is None:
            self._custom_actions = (CustomSoftwareAction(i18n_label_key='appimage.custom_action.install_file',
                                                         i18n_status_key='appimage.custom_action.install_file.status',
                                                         i18n_description_key='appimage.custom_action.install_file.desc',
                                                         manager=self,
                                                         manager_method='install_file',
                                                         icon_path=get_icon_path(),
                                                         requires_root=False,
                                                         requires_confirmation=False),
                                    CustomSoftwareAction('appimage.source.install', 'appimage.source.install',
                                                         get_icon_path(), 'install_source', requires_root=False,
                                                         manager=self, requires_internet=True, requires_confirmation=False),
                                    CustomSoftwareAction(i18n_label_key='appimage.custom_action.update_db',
                                                         i18n_status_key='appimage.custom_action.update_db.status',
                                                         i18n_description_key='appimage.custom_action.update_db.desc',
                                                         manager=self,
                                                         manager_method='update_database',
                                                         icon_path=get_icon_path(),
                                                         requires_root=False,
                                                         requires_internet=True))

        if self._get_self_appimage_running() and not self._is_self_installed():
            yield self.action_self_install

        yield from self._custom_actions

    def get_upgrade_requirements(self, pkgs: List[AppImage], root_password: Optional[str],
                                 watcher: ProcessWatcher) -> UpgradeRequirements:
        to_update = []
        for pkg in pkgs:
            if pkg.update_candidate:
                current_size = pkg.current_release.get('size')
                upgrade_size = pkg.update_candidate[2].size
                requirement = UpgradeRequirement(pkg, required_size=upgrade_size)
                if upgrade_size and current_size:
                    requirement.extra_size = upgrade_size - current_size
                to_update.append(requirement)
        return UpgradeRequirements([], [], to_update, [])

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

    def ignore_update(self, pkg: AppImage):
        with self._installation_lock() as root:
            self._current_installation(pkg, root)
            self._set_update_ignored(pkg, True)

    def _write_ignored_updates(self, names: Set[str]):
        path = Path(UPDATES_IGNORED_FILE)
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as stream:
            staged = Path(stream.name)
            try:
                stream.writelines(f'{name}\n' for name in sorted(names))
                stream.flush()
                os.fsync(stream.fileno())
                staged.replace(path)
            finally:
                staged.unlink(missing_ok=True)

    def revert_ignored_update(self, pkg: AppImage):
        with self._installation_lock() as root:
            self._current_installation(pkg, root)
            self._set_update_ignored(pkg, False)

    def _set_update_ignored(self, pkg, ignore):
        current_ignored = self._read_ignored_updates()
        specific = self._resolve_legacy_ignore(pkg.name, current_ignored)
        key = 'id:' + installation.installation_id(Path(pkg.get_disk_data_path()), pkg.install_id)
        updated = specific | {key} if ignore else specific - {key}
        if updated != current_ignored:
            self._write_ignored_updates(updated)
        pkg.updates_ignored = ignore

    def _resolve_legacy_ignore(self, name, ignored):
        if name not in ignored:
            return ignored
        specific = ignored - {name}
        for path in self._root().glob('*/data.json'):
            if path.parent.is_symlink() or path.is_symlink() or path.parent.name.startswith('.'):
                continue
            try:
                data = json.loads(path.read_text())
                if data.get('name') == name:
                    specific.add('id:' + installation.installation_id(path, data.get('install_id')))
            except (OSError, ValueError, TypeError, AttributeError):
                self.logger.warning('Could not read AppImage metadata at %s', path)
        return specific

    def update_database(self, root_password: Optional[str], watcher: ProcessWatcher) -> bool:
        try:
            self.catalogue.refresh(self.catalogue_adapter, 0, force=True)
            return True
        except (SourceError, OSError, sqlite3.Error) as error:
            self._report_source_error(watcher, error)
            return False

    def self_install(self, root_password: Optional[str], watcher: ProcessWatcher) -> bool:
        path = self._get_self_appimage_running()
        if not path or self._is_self_installed():
            return False
        app = AppImage(name=self.context.app_name, version=self.context.app_version,
                       categories=['System'], author=self.context.app_name, repository=self.app_repository,
                       license='zlib/libpng', imported=True, manual_update=True, local_file_path=path)
        return self._install(app, watcher).success

    def _is_self_installed(self) -> bool:
        return (self._root() / self.context.app_name / 'data.json').is_file()

    def _get_self_appimage_running(self) -> Optional[str]:
        file = os.getenv('APPIMAGE')

        if not file:
            return

        app_exec = os.getenv('APPRUN_STARTUP_EXEC_ARGS')

        if not app_exec:
            return

        if os.path.basename(app_exec).split(' ')[0] != self.context.app_name:
            return

        if not os.path.exists(file):
            return

        return file

    @property
    def action_self_install(self) -> CustomSoftwareAction:
        if self._action_self_install is None:
            self._action_self_install = CustomSoftwareAction(i18n_label_key='appimage.custom_action.self_install',
                                                             i18n_status_key='appimage.custom_action.self_install.status',
                                                             i18n_description_key='appimage.custom_action.self_install.desc',
                                                             manager=self,
                                                             manager_method='self_install',
                                                             icon_path=get_icon_path(),
                                                             requires_root=False,
                                                             refresh=True,
                                                             requires_internet=False)

        return self._action_self_install

    @property
    def app_repository(self) -> str:
        if self._app_repository is None:
            self._app_repository = "https://github.com/konkere/dylathleen"

        return self._app_repository
