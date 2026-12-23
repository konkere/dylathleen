"""Resolve one application icon per visible package, independently of the memory cache."""
import logging
import os
import stat
from copy import copy
from dataclasses import dataclass, replace
from html import escape
from threading import Event
from time import monotonic
from urllib.parse import urljoin, urlsplit

import requests
from PyQt5.QtCore import QObject, QRunnable, Qt, QThreadPool, QTimer, pyqtSignal
from PyQt5.QtGui import QIcon, QImage, QPixmap

from dylathleen.api.abstract.model import PackageStatus, SoftwarePackage
from dylathleen.commons import icon_cleanup, window_icons
from dylathleen.commons.desktop_icons import DesktopIcons
from dylathleen.commons.menu_entries import MenuError
from dylathleen.commons.icon_choices import IconChoice, IconChoices, icon_key
from dylathleen.commons.icon_import import import_image
from dylathleen.commons.icons import (MAX_LOCAL_BYTES, LocalIcons, RepositorySource, decode, read_response,
                                      needs_svg_fallback)
from dylathleen.commons.regex import RE_URL
from dylathleen.session import feedback
from dylathleen.view.qt.view_model import PackageKey, PackageView, package_view_key

MAX_DOWNLOAD_BYTES = 4 * 1024 * 1024


def read_file(path, *, follow_links=True):
    # Opening a FIFO must not strand a worker, even if a file was replaced since discovery.
    flags = os.O_RDONLY | os.O_NONBLOCK | (0 if follow_links else os.O_NOFOLLOW)
    with os.fdopen(os.open(path, flags), 'rb') as stream:
        info = os.fstat(stream.fileno())
        if stat.S_ISREG(info.st_mode) and 0 < info.st_size <= MAX_LOCAL_BYTES:
            return stream.read(MAX_LOCAL_BYTES + 1)


def theme_override(path):
    """Keep Qt's native size variants unless a file needs the compatibility reader."""
    try:
        content = read_file(path)
    except (OSError, ValueError):
        return QImage()
    if not content or len(content) > MAX_LOCAL_BYTES:
        return QImage()
    if needs_svg_fallback(content) and not content.startswith(b'\x89PNG'):
        return import_image(content, 'svg', theme=True) or QImage()
    if content.startswith(b'\x89PNG') and b'iCCP' in content:
        # A rejected image must not be reopened through the unchecked Qt theme loader.
        return decode(content) or QImage()


def named_override(name, theme, cancelled):
    for path in DesktopIcons(name, theme).candidates(MAX_LOCAL_BYTES, cancelled):
        return theme_override(path)


class FileIconCheck(QObject):
    checked = pyqtSignal(str, object)

    def request(self, name, path, cancelled=None):
        QThreadPool.globalInstance().start(_CheckIcon(name, path, self, cancelled))


class _CheckIcon(QRunnable):
    def __init__(self, name, path, result, cancelled):
        super().__init__()
        self.name = name
        self.path = path
        self.result = result
        self.cancelled = cancelled

    def run(self):
        if self.cancelled is None or not self.cancelled.is_set():
            self.result.checked.emit(self.name, theme_override(self.path))


def checked_icon(path, image):
    return QIcon(path) if image is None else QIcon(QPixmap.fromImage(image))


def download(url, cancelled):
    deadline = monotonic() + 15
    with requests.Session() as session:
        session.trust_env = False  # Never send credentials from .netrc to metadata URLs.
        for _ in range(5):
            parts = urlsplit(url)
            if (cancelled.is_set() or monotonic() >= deadline or parts.scheme not in ('http', 'https')
                    or not parts.hostname or parts.username is not None or parts.password is not None):
                return
            with session.get(url, stream=True, allow_redirects=False, timeout=(3, 5)) as response:
                if response.is_redirect:
                    url = urljoin(url, response.headers['Location'])
                    if parts.scheme == 'https' and urlsplit(url).scheme != 'https':
                        return
                    continue
                return read_response(response, MAX_DOWNLOAD_BYTES, cancelled, deadline)


@dataclass(frozen=True)
class IconSource:
    identity: PackageKey | None
    choice_key: str | None
    installed: bool
    path: str | None
    url: str | None
    ready: bool
    local: LocalIcons | None
    repository: RepositorySource | None

    @property
    def remote_location(self):
        return self.path if self.repository else self.url

    @classmethod
    def from_model(cls, model):
        path = model.get_disk_icon_path() if model.installed and model.supports_disk_cache() else None
        if path and path in (model.get_default_icon_path(), model.get_type_icon_path()):
            path = None
        repository = model.get_icon_repository()
        if repository:
            path = str(repository.path)
        local = model.get_local_icons()
        if isinstance(local, DesktopIcons):
            local = replace(local, theme=QIcon.themeName())
        url = model.icon_url
        return cls(package_view_key(model), icon_key(model), model.installed, path,
                   url if isinstance(url, str) and RE_URL.match(url) else None, model.status == PackageStatus.READY,
                   local, repository)


@dataclass(eq=False)
class IconRequest:
    row: PackageView
    model: SoftwarePackage
    source: IconSource
    icon: QIcon
    choice: IconChoice | None = None
    location: str | None = None
    preview: bool = False


@dataclass(frozen=True)
class _LocalSource:
    path: str | None
    local: LocalIcons | None
    choice_key: str | None
    theme: str = ''


class _Load(QRunnable):
    def __init__(self, location, remote, finished, logger, choices):
        super().__init__()
        self.location = location
        self.remote = remote
        self.finished = finished
        self.logger = logger
        self.cancelled = Event()
        self.choices = choices
        self.choice = None
        self.path = None
        self.use_theme = False

    def _candidates(self):
        path, local = self.location.path, self.location.local
        if path and not os.path.isabs(path):
            path = None
        if path and (not local or local.cache_first):
            yield path
        if local and not self.cancelled.is_set():
            try:
                yield from local.candidates(MAX_LOCAL_BYTES, self.cancelled)
            except Exception as error:
                self.logger.debug('Could not locate application icons (%s)', type(error).__name__)
        if path and local and not local.cache_first:
            yield path

    def _local_image(self):
        key = self.location.choice_key
        if key and not self.cancelled.is_set():
            try:
                self.choice, image = self.choices.load(key)
                if image is not None:
                    return image
            except (OSError, ValueError) as error:
                self.logger.warning('Ignoring unreadable personal icon (%s)', type(error).__name__)
        if self.location.path and not os.path.isabs(self.location.path):
            image = named_override(self.location.path, self.location.theme, self.cancelled)
            if image is None:
                self.use_theme = True
            elif not image.isNull():
                self.path = self.location.path
                return image
        for candidate in self._candidates():
            if self.cancelled.is_set():
                return
            try:
                content = candidate if isinstance(candidate, bytes) else read_file(candidate)
                if not self.cancelled.is_set():
                    image = decode(content)
                    if image is not None:
                        if not isinstance(candidate, bytes):
                            self.path = str(candidate)
                        return image
            except (OSError, ValueError):
                continue

    def run(self):
        image = content = None
        try:
            if self.remote:
                repository = None if isinstance(self.location, str) else self.location
                content = (repository.download(MAX_DOWNLOAD_BYTES, self.cancelled) if repository
                           else download(self.location, self.cancelled))
                if not self.cancelled.is_set():
                    image = decode(content, limit=MAX_DOWNLOAD_BYTES)
                    if repository and content and not self.cancelled.is_set():
                        if image is None:
                            repository.invalid_image()
                        else:
                            repository.store(content)
            else:
                image = self._local_image()
        except FileNotFoundError:
            pass
        except Exception as error:
            self.logger.debug('Could not load application icon (%s)', type(error).__name__)
        if not self.cancelled.is_set():
            self.finished.emit(self, image, content if self.remote and image is not None else None)


class _Save(QRunnable):
    def __init__(self, manager, model, content, logger):
        super().__init__()
        self.manager = manager
        self.model = copy(model)
        self.content = content
        self.logger = logger

    def run(self):
        try:
            if not os.path.lexists(self.model.get_disk_icon_path()):
                self.manager.cache_to_disk(pkg=self.model, icon_bytes=self.content, only_icon=True)
        except Exception:
            self.logger.exception('Could not cache application icon')


class _WindowCheck(QRunnable):
    """Run after a confirmed write or recheck previously saved choices in the inventory."""

    def __init__(self, store, models, result, key=None):
        super().__init__()
        self.store = store
        self.models = models
        self.result = result
        self.key = key
        self.since = 0
        self.resetting = False
        self.cancelled = Event()

    def run(self, direct=None):
        try:
            keys = {self.key} if self.key else window_icons.pending(self.store, self.models)
            if not keys:
                return
            if direct is None:
                direct = feedback.statuses(self.store, self.key, self.since, self.cancelled)
            selected = None
            for key in list(keys):
                if self.cancelled.is_set():
                    return
                status = direct.get(key)
                if self.resetting or isinstance(status, feedback.Closed):
                    continue
                if isinstance(status, feedback.Blocked) or status in feedback.ACTIVE:
                    self.result.emit(key, status)
                    keys.remove(key)
                    continue
                # Silence is not proof of a closed window. An interrupted
                # reset still needs cleanup even after the owner has exited.
                if selected is None:
                    selected, _ = self.store.session_choices()
                if key in selected:
                    self.result.emit(key, feedback.storage_issue(self.store) or 'blocked')
                    keys.remove(key)
            if not keys:
                return
            names = {key: window_icons.aliases(model) for key, model in self.models.items()}
            snapshot = None
            if sum(isinstance(direct.get(key), feedback.Closed) for key in keys) > 1:
                try:
                    snapshot = window_icons.probe()
                except window_icons.Limited:
                    pass
            for key in keys:
                if self.cancelled.is_set():
                    break
                others = {name for other, values in names.items() if other != key for name in values}
                answer = direct.get(key)
                closed = isinstance(answer, feedback.Closed) and not self.resetting
                status = window_icons.sync(self.store, self.models[key], snapshot=snapshot,
                                           neighbours=others, cancelled=self.cancelled, reset_only=not closed,
                                           closed=answer if closed else None)
                self.result.emit(key, status or (answer if answer in feedback.RESET else None))
        except Exception:
            logging.getLogger(__name__).debug('Could not check tasklist icons', exc_info=True)
            if self.key:
                self.result.emit(self.key, 'conflict')


class _ChangeChoice(QRunnable):
    def __init__(self, choices, key, selection, written, finished, check, **options):
        super().__init__()
        self.choices = choices
        self.key = key
        self.selection = selection
        self.check = check
        self.check.resetting = selection is None
        self.options = options
        self.written = written
        self.finished = finished

    def run(self):
        problem = None
        try:
            self.check.since = monotonic()
            if self.selection is None:
                self.choices.reset(self.key, **self.options)
            elif self.selection:
                self.choices.save(self.key, *self.selection, **self.options)
            else:
                self.choices.set_menu(self.key, **self.options)
        except Exception as error:
            if self.options['menu']:
                if not isinstance(error, MenuError):
                    error = MenuError('unavailable')
                old = self.options['expected']
                # A failed first binding still permits the confirmed personal choice.
                # Re-check the revision under lock, including any interrupted switch.
                if self.selection and not (old and old.menu):
                    try:
                        self.choices.save(self.key, *self.selection, model=self.options['model'],
                                          expected=old, check_previous=True)
                        error.personal_saved = True
                    except Exception as failure:
                        error = failure
            if not getattr(error, 'personal_saved', False):
                self.finished.emit(self.key, error, None)
                return
            problem = error

        # Wake the owner and refresh the row immediately. Only the picker
        # waits for direct feedback, never for the slower GTK discovery.
        self.written.emit(self.key)
        direct = warning = None
        if self.selection or self.check.resetting:
            try:
                direct = feedback.statuses(self.choices, self.key, self.check.since, self.check.cancelled)
                status = direct.get(self.key)
                if self.check.resetting:
                    if status in ('deferred', 'blocked', 'dynamic'):
                        warning = status
                elif isinstance(status, feedback.Blocked) or status == 'dynamic':
                    warning = status
                elif status is None or isinstance(status, feedback.Closed):
                    warning = feedback.storage_issue(self.choices)
            except Exception:
                logging.getLogger(__name__).debug('Could not diagnose saved icon', exc_info=True)
        self.finished.emit(self.key, problem, warning)
        self.check.run(direct)


class ApplicationIcons(QObject):
    changed = pyqtSignal(object)
    choice_finished = pyqtSignal(str, object)
    _written = pyqtSignal(str)
    _diagnosed = pyqtSignal(str, object, object)
    _window_checked = pyqtSignal(str, object)
    _finished = pyqtSignal(object, object, object)

    def __init__(self, parent, cache, placeholder, manager, logger, downloads, internet_checker):
        super().__init__(parent)
        self.cache = cache
        self.placeholder = placeholder
        self.manager = manager
        self.logger = logger
        self.downloads = downloads
        self.internet_checker = internet_checker
        self.choices = IconChoices()
        self._rows: dict[int, IconRequest] = {}
        self._pending: dict[object, tuple[_Load, dict[int, IconRequest]]] = {}
        # Slow network requests must not hold up local files.
        self._files = QThreadPool(self)
        self._files.setMaxThreadCount(2)
        self._network = QThreadPool(self)
        self._network.setMaxThreadCount(4)
        # Confirmed writes must survive page cancellation and preserve submission order.
        self._writes = QThreadPool(self)
        self._writes.setMaxThreadCount(1)
        self._installed = {}
        self._window_status = {}
        self._checking = None
        self._removing = False
        self._retry = QTimer(self, singleShot=True)
        self._retry.timeout.connect(self._periodic_check)
        self._window_checked.connect(self._window_result, Qt.QueuedConnection)
        self._written.connect(self._choice_written, Qt.QueuedConnection)
        self._diagnosed.connect(self._choice_diagnosed, Qt.QueuedConnection)
        self._finished.connect(self._complete, Qt.QueuedConnection)

    def cancel(self, wait=False):
        # A cancelled refresh may leave the current page visible, including the inspector.
        for job, _ in self._pending.values():
            job.cancelled.set()
        self._pending.clear()
        for pool in (self._network, self._files):
            pool.clear()
            if wait:
                pool.waitForDone()
        if wait:
            self._retry.stop()
            if self._checking:
                self._checking.cancelled.set()
            self._writes.waitForDone()

    def inventory(self, rows):
        self._installed = {key: copy(row.model) for row in rows if (key := icon_key(row.model))}
        self.check_windows()

    def _periodic_check(self):
        if self._writes.activeThreadCount():
            self._retry.start(15000)
        else:
            self.check_windows()

    def removing(self, active, removed=None):
        # A periodic check against the pre-removal inventory could withdraw
        # files even when the user opted out of cleanup.
        self._removing = active
        if active:
            self._retry.stop()
            if self._checking:
                self._checking.cancelled.set()
        else:
            # A failed inventory refresh must not re-enable a stale timer target.
            for model in removed or ():
                key = icon_cleanup.removed_key(model)
                self._installed.pop(key, None)
                self._window_status.pop(key, None)
            self._retry.start(15000)

    def check_windows(self):
        if self._checking:
            self._checking.cancelled.set()
        if self._installed and not self._removing:
            self._checking = _WindowCheck(self.choices, self._installed, self._window_checked)
            self._writes.start(self._checking)

    def window_status(self, row):
        status = self._window_status.get(icon_key(row.model))
        return status.code if isinstance(status, (window_icons.Issue, feedback.Blocked)) else status

    def window_warning(self, row):
        status = self._window_status.get(icon_key(row.model))
        return status if isinstance(status, feedback.Blocked) or status in ('dynamic', 'deferred', 'blocked') else None

    def window_tooltip(self, row, i18n):
        status = self._window_status.get(icon_key(row.model))
        if not isinstance(status, (window_icons.Issue, feedback.Blocked)) or not status.path:
            return ''
        lines = [str(status.path)]
        if status.details:
            if status.code == 'alternate':
                lines.append(i18n['icons.window.writable'])
            lines.append(status.details)
        return '<qt>' + '<br>'.join(escape(line).replace('\n', '<br>') for line in lines) + '</qt>'

    def _window_result(self, key, status, *, retry=True):
        code = 'blocked' if isinstance(status, feedback.Blocked) else (
            status.code if isinstance(status, window_icons.Issue) else status)
        if retry and key in self._installed and code in ('waiting', 'ready', 'alternate', 'shared', 'native', 'theme', 'identity',
                                                'launcher', 'consumer', 'scan', 'multiple', 'userfile', 'changed',
                                                *feedback.ACTIVE):
            if not self._retry.isActive():
                self._retry.start(15000)
        if self._window_status.get(key) != status:
            self._window_status[key] = status
            for request in list(self._rows.values()):
                if not request.preview and request.source.choice_key == key:
                    self.changed.emit(request.row)

    def reset(self):
        self.cancel()
        self._rows.clear()

    def icon(self, row):
        request = self._rows.get(id(row))
        return request.icon if request and request.model is row.model else self.placeholder

    def choice(self, row):
        request = self._rows.get(id(row))
        if request and request.model is row.model:
            return request.choice

    def location(self, row):
        request = self._rows.get(id(row))
        if request and request.model is row.model:
            return request.choice.location if request.choice else request.location

    def automatic_preview(self, row):
        """Use the ordinary local resolver and warm cache without touching the displayed row."""
        preview = copy(row)
        self.request(preview, preview=True)
        return preview

    def release_preview(self, preview):
        request = self._rows.get(id(preview))
        if request and request.preview:
            del self._rows[id(preview)]

    def save_choice(self, row, image, source, location, *, menu=None, approved=None):
        if not isinstance(image, QImage):
            raise ValueError('Expected an application icon image')
        self._change_choice(row, (QImage(image), source, location), menu, approved)

    def set_menu(self, row, enabled, approved=None):
        self._change_choice(row, (), enabled, approved)

    def reset_choice(self, row):
        self._change_choice(row, None, False)

    def _change_choice(self, row, selection, menu, approved=None):
        request = self._rows.get(id(row))
        key = icon_key(row.model)
        if (not key or not request or request.preview or request.model is not row.model
                or request.source.choice_key != key):
            raise ValueError('Missing or stale installation')
        if menu is None:
            menu = bool(request.choice and request.choice.menu)
        model = copy(row.model)
        self._installed = {**self._installed, key: model}
        check = _WindowCheck(self.choices, self._installed, self._window_checked, key)
        self._writes.start(_ChangeChoice(self.choices, key, selection, self._written, self._diagnosed, check, model=model,
                                         menu=menu, approved=approved, expected=request.choice, allow_detach=True), 1)

    def _choice_written(self, key):
        from dylathleen.session.ipc import wake
        wake('--icons', lambda status: self.logger.debug('Window icon session active: %s', status['icons']))
        self._window_status.pop(key, None)
        # Do not let a previous load (even of this same path) satisfy the new selection.
        for location, (job, targets) in list(self._pending.items()):
            for target, request in list(targets.items()):
                if request.source.choice_key == key:
                    del targets[target]
            if not targets:
                job.cancelled.set()
                del self._pending[location]
        for request in list(self._rows.values()):
            if not request.preview and request.source.choice_key == key and icon_key(request.row.model) == key:
                self.request(request.row)
                self.changed.emit(request.row)

    def _choice_diagnosed(self, key, error, warning):
        if warning:
            self._window_result(key, warning, retry=False)
        self.choice_finished.emit(key, error)

    def request(self, row, *, preview=False):
        source = IconSource.from_model(row.model)
        request = IconRequest(row, row.model, source, self.placeholder, preview=preview)
        self._rows[id(row)] = request
        path = source.path
        local = source.local
        choice_key = None if preview else source.choice_key
        if path or local or choice_key:
            theme = QIcon.themeName() if path and not os.path.isabs(path) else ''
            self._enqueue(request, _LocalSource(path, local, choice_key, theme), remote=False)
        else:
            self._fallback(request)

    def _fallback(self, request):
        remote = request.source.repository or request.source.url
        if remote:
            data = self.cache.get(str(remote)) if self.cache else None
            icon = data.get('icon') if isinstance(data, dict) else None
            if isinstance(icon, QIcon) and not icon.pixmap(16, 16).isNull():
                request.icon = icon
                request.location = request.source.remote_location
                if not request.preview:
                    self._save_download(request, data.get('bytes'))
            elif (not request.preview and self.downloads and request.source.ready
                  and not (self.internet_checker and self.internet_checker.offline)):
                self._enqueue(request, remote, remote=True)

    def _save_download(self, request, content):
        # A URL can be shared by installations with independent disk caches.
        path = request.source.path
        if content and self.manager and not request.source.repository and path and os.path.isabs(path):
            self._files.start(_Save(self.manager, request.model, content, self.logger))

    def _enqueue(self, request, location, remote):
        if location not in self._pending:
            job = _Load(location, remote, self._finished, self.logger, self.choices)
            self._pending[location] = job, {}
            (self._network if remote else self._files).start(job)
        _, targets = self._pending[location]
        targets[id(request.row)] = request

    def _complete(self, job, image, content):
        # A page may be reopened with the same objects and URL while an old signal is queued.
        pending = self._pending.get(job.location)
        if pending is None or pending[0] is not job:
            return
        del self._pending[job.location]
        icon = None
        for key, request in pending[1].items():
            if (self._rows.get(key) is not request or request.row.model is not request.model
                    or IconSource.from_model(request.model) != request.source):
                continue
            if job.use_theme:
                native = QIcon.fromTheme(request.source.path)
                if not native.isNull() and not native.pixmap(16, 16).isNull():
                    request.icon = native
                    request.location = request.source.path
                    self.changed.emit(request.row)
                    continue
            if image is None:
                if job.remote:
                    continue
                self._fallback(request)
            else:
                if icon is None:
                    icon = QIcon(QPixmap.fromImage(image))
                    if job.remote and self.cache:
                        self.cache.add(str(job.location), {'icon': icon, 'bytes': content})
                request.icon = icon
                request.choice = job.choice
                if job.remote:
                    request.location = request.source.remote_location
                    self._save_download(request, content)
                else:
                    request.location = job.path or request.model.icon_url
            if request.icon is not self.placeholder:
                self.changed.emit(request.row)
