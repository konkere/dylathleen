"""Read icons for one installed Flatpak ref without querying a remote."""
import os
from dataclasses import dataclass
from pathlib import Path

from dylathleen.commons.icons import confined_file
from dylathleen.gems.flatpak.launchers import FlatpakTarget, REF_PART

SIZES = ('256x256', '128x128', '128x128@2', '64x64@2', '64x64', '512x512', '96x96', '48x48', '32x32')


def installation_root(scope):
    if scope == 'system':
        return Path(os.getenv('FLATPAK_SYSTEM_DIR') or '/var/lib/flatpak')
    data = Path(os.getenv('XDG_DATA_HOME') or Path.home() / '.local/share')
    return Path(os.getenv('FLATPAK_USER_DIR') or data / 'flatpak')


@dataclass(frozen=True)
class FlatpakIcons:
    target: FlatpakTarget
    origin: str | None
    commit: str | None
    cache_first = True

    def candidates(self, limit, cancelled):
        target = self.target
        root = installation_root(target.installation)
        if not root.is_absolute():
            return
        root = root.resolve()
        branch = root / 'app' / target.ref
        active = (branch / 'active').resolve()
        # A concurrent update can switch the active symlink after the inventory was read.
        if active.parent != branch or (self.commit and not active.name.startswith(self.commit)):
            return
        for share in (active / 'export/share', active / 'files/share', root / 'exports/share'):
            icons = share / 'icons/hicolor'
            for size in ('scalable', *SIZES):
                if cancelled.is_set():
                    return
                suffix = 'svg' if size == 'scalable' else 'png'
                path = confined_file(icons / size / 'apps' / f'{target.id}.{suffix}', active)
                if path:
                    yield path

        yield from self._appstream(active / 'files/share/app-info/icons/flatpak', active)
        # Remote icon directories have no branch component. Never infer flathub
        # or use the default catalogue for a parallel development branch.
        if target.branch == 'stable' and self.origin and REF_PART.fullmatch(self.origin):
            remote = root / 'appstream' / self.origin / target.arch
            yield from self._appstream(remote / 'active/icons', remote)

    def _appstream(self, icons, directory):
        for size in SIZES:
            path = confined_file(icons / size / f'{self.target.id}.png', directory)
            if path:
                yield path
