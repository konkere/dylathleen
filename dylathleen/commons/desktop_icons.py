"""Use the same effective desktop entries as the launch profile."""
from dataclasses import dataclass
from pathlib import Path

from dylathleen.commons.desktop_entry import application_dirs


def selected_icon(package):
    if not package.installed:
        return
    command = package.launch_state.command
    selected = package.launch_profile.desktop or (command.desktop if command else '')
    # Multiple launch targets (e.g. main and tray) can share one icon. Never
    # infer which launch target the user intended from directory order.
    names = {choice.icon for _, choice in package.launch_choices
             if choice.icon is not None and (not selected or choice.desktop == selected)}
    if len(names) == 1:
        return names.pop() or None


@dataclass(frozen=True)
class DesktopIcons:
    name: str
    theme: str = ''
    cache_first = False

    def candidates(self, limit, cancelled):
        path = Path(self.name)
        if path.is_absolute():
            yield path
            return
        if not self.name or path.name != self.name or self.name in ('.', '..'):
            return

        filenames = (self.name,) if path.suffix.lower() in ('.png', '.svg', '.xpm') else (
            self.name + '.svg', self.name + '.png', self.name + '.xpm')
        for directory in self._directories():
            if cancelled.is_set():
                return
            for filename in filenames:
                candidate = directory / filename
                if candidate.is_file():
                    yield candidate

    def _directories(self):
        roots = [directory.parent for directory in application_dirs()]
        legacy = Path.home() / '.icons'
        icons = (legacy, *(root / 'icons' for root in roots))
        sizes = ('scalable', '256x256', '128x128', '512x512', '96x96', '64x64', '48x48', '32x32', '24x24', '16x16')
        for theme in dict.fromkeys((self.theme, 'hicolor')):
            if theme and theme != '..' and Path(theme).name == theme:
                for root in icons:
                    base = root / theme
                    if base.is_dir():
                        for size in sizes:
                            yield base / size / 'apps'
                            yield base / 'apps' / size.split('x')[0]
        yield from icons
        for root in roots:
            yield root / 'pixmaps'
