"""Resolve one application icon per visible package, independently of the memory cache."""
import os
import stat
from copy import copy
from dataclasses import dataclass, replace
from threading import Event
from time import monotonic
from urllib.parse import urljoin, urlsplit

import requests
from PyQt5.QtCore import QBuffer, QIODevice, QObject, QRunnable, QSize, Qt, QThreadPool, pyqtSignal
from PyQt5.QtGui import QIcon, QImageReader, QPixmap

from dylathleen.api.abstract.model import PackageStatus, SoftwarePackage
from dylathleen.commons.desktop_icons import DesktopIcons
from dylathleen.commons.icons import LocalIcons, RepositorySource, read_response
from dylathleen.commons.regex import RE_URL
from dylathleen.view.qt.view_model import PackageKey, PackageView, package_view_key

MAX_LOCAL_BYTES = 16 * 1024 * 1024
MAX_DOWNLOAD_BYTES = 4 * 1024 * 1024
MAX_SIDE = 4096
# The largest consumer is the 80 logical pixel inspector, including high DPI displays.
PREVIEW_SIZE = QSize(256, 256)


def read_file(path):
    # Opening a FIFO must not strand a worker, even if a file was replaced since discovery.
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK), 'rb') as stream:
        info = os.fstat(stream.fileno())
        if stat.S_ISREG(info.st_mode) and 0 < info.st_size <= MAX_LOCAL_BYTES:
            return stream.read(MAX_LOCAL_BYTES + 1)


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


def decode(content, *, limit=MAX_LOCAL_BYTES):
    """Bound the input and declared dimensions before asking Qt to allocate the preview."""
    if not content or len(content) > limit:
        return
    buffer = QBuffer()
    buffer.setData(content)
    buffer.open(QIODevice.ReadOnly)
    reader = QImageReader(buffer)
    size = reader.size()
    if size.isEmpty() or max(size.width(), size.height()) > MAX_SIDE:
        return
    if max(size.width(), size.height()) > PREVIEW_SIZE.width():
        reader.setScaledSize(size.scaled(PREVIEW_SIZE, Qt.KeepAspectRatio))
    image = reader.read()
    if not image.isNull():
        return image


@dataclass(frozen=True)
class IconSource:
    identity: PackageKey | None
    installed: bool
    path: str | None
    url: str | None
    ready: bool
    local: LocalIcons | None
    repository: RepositorySource | None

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
        return cls(package_view_key(model), model.installed, path,
                   url if isinstance(url, str) and RE_URL.match(url) else None, model.status == PackageStatus.READY,
                   local, repository)


@dataclass(eq=False)
class IconRequest:
    row: PackageView
    model: SoftwarePackage
    source: IconSource
    icon: QIcon


class _Load(QRunnable):
    def __init__(self, location, remote, finished, logger):
        super().__init__()
        self.location = location
        self.remote = remote
        self.finished = finished
        self.logger = logger
        self.cancelled = Event()

    def _candidates(self):
        path, local = self.location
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
        for candidate in self._candidates():
            if self.cancelled.is_set():
                return
            try:
                content = candidate if isinstance(candidate, bytes) else read_file(candidate)
                if not self.cancelled.is_set():
                    image = decode(content)
                    if image is not None:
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


class ApplicationIcons(QObject):
    changed = pyqtSignal(object)
    _finished = pyqtSignal(object, object, object)

    def __init__(self, parent, cache, placeholder, manager, logger, downloads, internet_checker):
        super().__init__(parent)
        self.cache = cache
        self.placeholder = placeholder
        self.manager = manager
        self.logger = logger
        self.downloads = downloads
        self.internet_checker = internet_checker
        self._rows: dict[int, IconRequest] = {}
        self._pending: dict[object, tuple[_Load, dict[int, IconRequest]]] = {}
        # Slow network requests must not hold up local files.
        self._files = QThreadPool(self)
        self._files.setMaxThreadCount(2)
        self._network = QThreadPool(self)
        self._network.setMaxThreadCount(4)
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

    def reset(self):
        self.cancel()
        self._rows.clear()

    def icon(self, row):
        request = self._rows.get(id(row))
        return request.icon if request and request.model is row.model else self.placeholder

    def request(self, row):
        source = IconSource.from_model(row.model)
        request = IconRequest(row, row.model, source, self.placeholder)
        self._rows[id(row)] = request
        path = source.path
        if path and not os.path.isabs(path):
            icon = QIcon.fromTheme(path)
            path = None
            if not icon.isNull() and not icon.pixmap(16, 16).isNull():
                request.icon = icon
                return
        if path or source.local:
            self._enqueue(request, (path, source.local), remote=False)
        else:
            self._fallback(request)

    def _fallback(self, request):
        remote = request.source.repository or request.source.url
        if remote:
            data = self.cache.get(str(remote)) if self.cache else None
            icon = data.get('icon') if isinstance(data, dict) else None
            if isinstance(icon, QIcon) and not icon.pixmap(16, 16).isNull():
                request.icon = icon
            elif self.downloads and request.source.ready and not (self.internet_checker and self.internet_checker.offline):
                self._enqueue(request, remote, remote=True)

    def _enqueue(self, request, location, remote):
        if location not in self._pending:
            job = _Load(location, remote, self._finished, self.logger)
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
                if (job.remote and not request.source.repository and self.manager and request.source.path
                        and os.path.isabs(request.source.path)):
                    self._files.start(_Save(self.manager, request.model, content, self.logger))
            if request.icon is not self.placeholder:
                self.changed.emit(request.row)
