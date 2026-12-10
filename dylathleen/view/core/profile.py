"""Identity and private storage for a desktop entry point."""

import os
from dataclasses import dataclass
from pathlib import Path

from dylathleen import DISPLAY_NAME, __app_name__, __version__
from dylathleen.api.paths import CACHE_DIR, CONFIG_DIR, LOGS_DIR, USER_THEMES_DIR


@dataclass(frozen=True)
class InterfaceProfile:
    command: str
    title: str
    version: str
    config_dir: Path
    cache_dir: Path
    themes_dir: Path
    logs_dir: Path

    @property
    def preview(self) -> bool:
        return self.command == 'dylathleen-preview'


_profile = InterfaceProfile(__app_name__, DISPLAY_NAME, __version__, Path(CONFIG_DIR), Path(CACHE_DIR),
                            Path(USER_THEMES_DIR), Path(LOGS_DIR))


def get_profile() -> InterfaceProfile:
    return _profile


def _xdg_dir(variable: str, fallback: str) -> Path:
    directory = Path(os.environ.get(variable, ''))
    return directory if directory.is_absolute() else Path.home() / fallback


def activate_preview(version: str) -> None:
    global _profile
    command = 'dylathleen-preview'
    config_dir = _xdg_dir('XDG_CONFIG_HOME', '.config') / command
    cache_dir = _xdg_dir('XDG_CACHE_HOME', '.cache') / command
    themes_dir = _xdg_dir('XDG_DATA_HOME', '.local/share') / command / 'themes'
    _profile = InterfaceProfile(command, 'Dylath-Leen Preview', version, config_dir, cache_dir,
                                themes_dir, cache_dir / 'logs')
