"""Resolve installed Snap icons by instance and the selected launch command."""
import configparser
import logging
from dataclasses import dataclass
from pathlib import Path

from dylathleen.commons.desktop_entry import unescape
from dylathleen.commons.icons import confined_file
from dylathleen.gems.snap import snap
from dylathleen.gems.snap.snapd import SnapdClient

DESKTOP_DIR = Path('/var/lib/snapd/desktop/applications')


@dataclass(frozen=True)
class SnapIcons:
    instance: str
    revision: str | None
    local_api: bool
    selector: str
    desktop: str
    cache_first = False

    def candidates(self, limit, cancelled):
        if self.local_api and not cancelled.is_set():
            client = SnapdClient(logging.getLogger(__name__))
            try:
                content = client.icon(self.instance, limit, cancelled)
            finally:
                client.session.close()
            if content:
                yield content

        if cancelled.is_set():
            return
        mount = snap._mount(self.instance)
        if not mount:
            return
        directory = mount.resolve() / self.instance
        active = (directory / 'current').resolve(strict=True)
        if active.parent != directory or (self.revision and active.name != self.revision):
            return
        desktop_icon = self._desktop_icon(active)
        if desktop_icon:
            yield desktop_icon
        for name in ('icon.svg', 'icon.png'):
            path = confined_file(active / 'meta/gui' / name, active)
            if path and path != desktop_icon:
                yield path

    def _desktop_icon(self, active):
        if not self.desktop or not self.selector:
            return
        path = confined_file(Path(self.desktop), DESKTOP_DIR)
        if not path:
            return
        parser = configparser.ConfigParser(interpolation=None, delimiters=('=',), strict=False)
        parser.optionxform = str
        try:
            if path.stat().st_size > 256 * 1024:
                return
            parser.read_string(path.read_text(encoding='utf-8'))
            entry = parser['Desktop Entry']
            command = entry.get('X-SnapAppName', '')
            if (entry.get('Type') != 'Application' or entry.get('X-SnapInstanceName') != self.instance
                    or not snap.NAME.fullmatch(command) or snap._qualified_name(self.instance, command) != self.selector):
                return
            icon = Path(unescape(entry.get('Icon', '')))
            if icon.is_absolute():
                return confined_file(icon, active)
        except (OSError, UnicodeError, configparser.Error, KeyError, ValueError):
            return None
