"""Read-only alternatives for the selected installation. Never change automatic resolution."""
import os
from copy import copy
from dataclasses import replace
from pathlib import Path
from threading import Event
from time import monotonic
from urllib.parse import urlsplit

import requests
from PyQt5.QtCore import QObject, QRunnable, pyqtSignal
from PyQt5.QtGui import QIcon

from dylathleen.commons.desktop_icons import DesktopIcons
from dylathleen.commons.icon_import import import_image
from dylathleen.commons.icons import MAX_LOCAL_BYTES, decode, read_response
from dylathleen.commons.window_icons import snap_fallback
from dylathleen.gems.snap.icons import SnapIcons
from dylathleen.view.qt.application_icons import MAX_DOWNLOAD_BYTES, IconSource, named_override, read_file


class CandidateResults(QObject):
    found = pyqtSignal(str, str, object)
    finished = pyqtSignal()


def _sources(source, commands, theme, automatic):
    """Use only the backend's effective launch choices, including unselected commands."""
    if isinstance(source.local, SnapIcons) and automatic == f'/v2/icons/{source.local.instance}/icon':
        yield replace(source.local, local_api=False)
    elif source.local:
        yield source.local
    for command in commands:
        if isinstance(source.local, SnapIcons):
            if command.desktop and command.selector and command.desktop != source.local.desktop:
                yield replace(source.local, local_api=False, selector=command.selector, desktop=command.desktop)
        elif command.icon:
            yield DesktopIcons(command.icon, theme)
    if source.path and not os.path.isabs(source.path):
        yield DesktopIcons(source.path, theme)


def _paths(source, commands, theme, automatic, cancelled):
    if source.path and os.path.isabs(source.path):
        yield 'local', Path(source.path)
    for local in dict.fromkeys(_sources(source, commands, theme, automatic)):
        if cancelled.is_set():
            return
        kind = 'desktop' if isinstance(local, DesktopIcons) else 'local'
        if kind == 'desktop' and Path(local.name).name == local.name and local.name not in ('.', '..'):
            yield 'desktop', local.name
        try:
            yield from ((kind, path) for path in local.candidates(MAX_LOCAL_BYTES, cancelled))
        except (OSError, ValueError, RuntimeError, requests.RequestException):
            continue


def _catalogue(url, cancelled):
    parts = urlsplit(url)
    allowed = ('appimage.github.io', 'flathub.org', 'dl.flathub.org', 'snapcraft.io', 'dashboard.snapcraft.io')
    if parts.scheme != 'https' or parts.netloc not in allowed:
        return
    with requests.Session() as session:
        session.trust_env = False
        deadline = monotonic() + 15
        with session.get(url, stream=True, allow_redirects=False, timeout=(3, 5)) as response:
            data = read_response(response, MAX_DOWNLOAD_BYTES, cancelled, deadline)
            if data:
                yield url, data


class FindCandidates(QRunnable):
    def __init__(self, model, icons, results, cancelled: Event, automatic):
        super().__init__()
        self.source = IconSource.from_model(model)
        self.snap = copy(model) if isinstance(self.source.local, SnapIcons) and self.source.choice_key else None
        self.choices = icons.choices
        self.commands = tuple(command for _, command in getattr(model, 'launch_choices', ()))
        self.theme = QIcon.themeName()
        self.snap_url = model.icon_url
        self.online = icons.downloads and self.source.ready and not (
            icons.internet_checker and icons.internet_checker.offline)
        self.cache = icons.cache
        self.automatic = automatic
        self.results = results
        self.cancelled = cancelled
        self.logger = icons.logger

    def _local(self):
        seen = set()
        for kind, candidate in _paths(self.source, self.commands, self.theme, self.automatic, self.cancelled):
            if self.cancelled.is_set() or len(seen) >= 64:
                return
            location = self.snap_url if isinstance(candidate, bytes) else str(candidate)
            if not location or location == self.automatic or location in seen:
                continue
            seen.add(location)
            if isinstance(candidate, str):
                image = named_override(location, self.theme, self.cancelled)
                if image is None or not image.isNull():
                    self.results.found.emit(kind, location, image)
                continue
            try:
                if isinstance(candidate, bytes):
                    kind, content = 'snapd', candidate
                else:
                    content = read_file(candidate)
                    if 'appstream' in candidate.parts or 'app-info' in candidate.parts:
                        kind = 'appstream'
                image = decode(content)
                if image is not None:
                    self.results.found.emit(kind, location, image)
            except (OSError, ValueError):
                continue

    def _panel(self):
        if self.snap is None or not self.source.local.desktop:
            return
        choice, _ = self.choices.load(self.source.choice_key)
        fallback = snap_fallback(self.snap, choice)
        if fallback and not self.cancelled.is_set() and str(fallback[0]) != self.automatic:
            self.results.found.emit('local', str(fallback[0]), fallback[1])

    def _remote(self):
        source = self.source
        remote = source.repository or source.url
        if not remote or (not source.repository and self.automatic == source.url):
            return
        key = 'icon-alternatives:' + str(remote)
        cached = self.cache.get(key) if self.cache else None
        if cached is not None:
            for entry in cached:
                self.results.found.emit(*entry)
            return
        if not self.online:
            return
        if source.repository:
            kind = 'repository'
            candidates = source.repository.alternatives(MAX_DOWNLOAD_BYTES, self.cancelled)
        else:
            kind = 'catalogue'
            candidates = _catalogue(source.url, self.cancelled)
        entries = []
        for location, data in candidates:
            if self.cancelled.is_set():
                return
            image = import_image(data, 'png' if data.startswith(b'\x89PNG') else 'svg')
            if image is not None:
                entry = kind, location, image
                entries.append(entry)
                self.results.found.emit(*entry)
        if self.cache and not self.cancelled.is_set():
            self.cache.add(key, entries)

    def run(self):
        for discover in (self._local, self._panel, self._remote):
            if self.cancelled.is_set():
                return
            try:
                discover()
            except Exception as error:
                self.logger.debug('Could not discover icon alternatives (%s)', type(error).__name__)
        self.results.finished.emit()
