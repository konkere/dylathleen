"""Resolve the current executable of a managed AppImage at launch time."""
import json
import os
from dataclasses import dataclass

from dylathleen.api.paths import DESKTOP_ENTRIES_DIR
from dylathleen.commons.command_launcher import LauncherError, TOKEN, launcher_script
from dylathleen.gems.appimage import INSTALLATION_DIR, installation
from dylathleen.gems.appimage.config import AppImageConfigManager

CLI = '/usr/bin/dylathleen-cli'
SSH_ENV = ('GDK_BACKEND=x11', 'QT_QPA_PLATFORM=xcb')


@dataclass(frozen=True)
class AppImageTarget:
    install_id: str
    command_hint: str = 'appimage'

    backend = 'appimage'
    bus_method = 'AppImageLauncher'
    shared = False

    def __post_init__(self):
        if not isinstance(self.install_id, str) or not TOKEN.fullmatch(self.install_id):
            raise LauncherError('invalid_target')

    @classmethod
    def from_key(cls, key):
        prefix, _, identifier = key.partition(':')
        if prefix != 'appimage':
            raise LauncherError('invalid_target')
        return cls(identifier)

    @property
    def key(self):
        return f'appimage:{self.install_id}'

    def script(self, ssh, creator):
        command = (CLI, 'run-appimage', str(creator), self.install_id, '--')
        forwarded = ('/usr/bin/env', *SSH_ENV, *command) if ssh else None
        return launcher_script(command, forwarded)

    def executable(self, root):
        matches = []
        for metadata in root.glob('*/data.json'):
            live = metadata.parent
            if live.name.startswith('.') or live.is_symlink() or metadata.is_symlink() or not metadata.is_file():
                continue
            try:
                data = json.loads(metadata.read_text())
                if installation.installation_id(metadata, data.get('install_id')) == self.install_id:
                    matches.append((live, data.get('symlink')))
            except (OSError, ValueError, AttributeError):
                continue
        if len(matches) != 1:
            raise LauncherError('invalid_target')
        live, symlink = matches[0]
        try:
            image = installation.installed_image(live, symlink)
        except (OSError, RuntimeError, TypeError, ValueError):
            image = installation.installed_image(live, None)
        if not os.access(image, os.X_OK):
            raise LauncherError('invalid_target')
        return image


def run_appimage(creator, identifier, arguments):
    if creator <= 0 or os.getuid() != creator or os.geteuid() != creator:
        raise LauncherError('appimage_foreign_user')
    target = AppImageTarget(identifier)
    with installation.locked_root(AppImageConfigManager(), INSTALLATION_DIR, DESKTOP_ENTRIES_DIR) as root:
        image = target.executable(root)
        # The close-on-exec lock stays held until the kernel opens the selected version.
        os.execv(image, [str(image), *arguments])
