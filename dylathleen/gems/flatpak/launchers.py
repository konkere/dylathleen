"""Build a short command for a particular Flatpak deployment."""
import re
import subprocess
from dataclasses import dataclass

from dylathleen.commons.command_launcher import LauncherError, launcher_script
from dylathleen.gems.flatpak.flatpak import launch_args

FLATPAK = '/usr/bin/flatpak'
APP_ID = re.compile(r'(?:[A-Za-z0-9_][A-Za-z0-9_-]*\.){2,}[A-Za-z0-9_][A-Za-z0-9_-]*')
REF_PART = re.compile(r'[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}')
SSH_OPTIONS = ('--socket=x11', '--share=network', '--nosocket=wayland',
               '--env=GDK_BACKEND=x11', '--env=QT_QPA_PLATFORM=xcb')


@dataclass(frozen=True)
class FlatpakTarget:
    backend = 'flatpak'
    bus_method = 'FlatpakLauncher'
    installation: str
    id: str
    arch: str
    branch: str

    def __post_init__(self):
        if (self.installation not in ('user', 'system') or not self.id or len(self.id) > 255
                or not APP_ID.fullmatch(self.id) or not self.arch or not REF_PART.fullmatch(self.arch)
                or not self.branch or not REF_PART.fullmatch(self.branch)):
            raise LauncherError('invalid_target')

    @classmethod
    def for_package(cls, package):
        return cls(package.installation, package.id, package.arch, package.branch)

    @classmethod
    def from_key(cls, key):
        parts = key.split(':')
        if len(parts) != 5 or parts[0] != 'flatpak':
            raise LauncherError('invalid_target')
        return cls(*parts[1:])

    @property
    def key(self):
        return f'flatpak:{self.installation}:{self.id}:{self.arch}:{self.branch}'

    @property
    def ref(self):
        return f'{self.id}/{self.arch}/{self.branch}'

    @property
    def command_hint(self):
        return self.id.rsplit('.', 1)[-1]

    @property
    def shared(self):
        return self.installation == 'system'

    def script(self, ssh=False, creator=None):
        args = launch_args(self)
        normal = (FLATPAK, *args[1:])
        forwarded = (FLATPAK, args[1], *SSH_OPTIONS, *args[2:]) if ssh else None
        return launcher_script(normal, forwarded)

    def system_installed(self):
        refs = subprocess.check_output((FLATPAK, 'list', '--system', '--all', '--app', '--columns=ref'),
                                       text=True, timeout=30, stdin=subprocess.DEVNULL,
                                       env={'HOME': '/root', 'PATH': '/usr/bin:/bin', 'LC_ALL': 'C.UTF-8'})
        return any(ref.strip().removeprefix('app/') == self.ref for ref in refs.splitlines())
