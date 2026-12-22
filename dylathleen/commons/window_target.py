"""Match a local X client to one current installation, independently of window titles."""
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

from dylathleen.commons.desktop_entry import executable_path
from dylathleen.commons.menu_entries import directories, source_for, MenuError


@dataclass(frozen=True)
class Target:
    backend: str
    path: Path
    desktop: Path | None = None
    startup: str = ''

    @property
    def binding(self):
        info = self.path.stat()
        return [str(self.path), info.st_dev, info.st_ino, info.st_mtime_ns, self.startup]

    def owns(self, pid):
        if pid <= 0:
            return False
        proc = Path('/proc') / str(pid)
        try:
            if proc.stat().st_uid != os.geteuid():
                return False
            exe = proc / 'exe'
            if self.backend == 'flatpak':
                # Compare the live mount, not a namespace-local PID or an app ID alone.
                return (proc / 'root/app').samefile(self.path)
            if self.backend == 'snap':
                return exe.resolve(strict=True).is_relative_to(self.path)
            if exe.samefile(self.path):
                return True
            if self.backend == 'AppImage':
                env = dict(item.split(b'=', 1) for item in (proc / 'environ').read_bytes().split(b'\0') if b'=' in item)
                mount = Path(os.fsdecode(env[b'APPDIR']))
                return (env[b'APPIMAGE'] == os.fsencode(self.path) and mount.name.startswith('.mount_')
                        and mount.is_mount() and exe.resolve(strict=True).is_relative_to(mount))
        except (OSError, KeyError, ValueError):
            return False
        return False


def _flatpak(model):
    from dylathleen.gems.flatpak.icons import installation_root
    from dylathleen.gems.flatpak.launchers import FlatpakTarget

    target = FlatpakTarget.for_package(model)
    output = subprocess.check_output(['/usr/bin/flatpak', 'list', '--app', '--all',
                                      '--columns=application,arch,branch,origin,installation,active'],
                                     timeout=5, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                     text=True, env=dict(os.environ, LC_ALL='C.UTF-8'))
    rows = [row.split('\t') for row in output.splitlines() if row.split('\t')[0] == target.id]
    active = (installation_root(target.installation) / 'app' / target.ref / 'active').resolve(strict=True)
    if (len(rows) != 1 or len(rows[0]) != 6 or not model.origin or
            rows[0][1:5] != [target.arch, target.branch, model.origin, target.installation]
            or not rows[0][5] or not active.name.startswith(rows[0][5])):
        raise MenuError()
    return active / 'files'


def identify(model, choice):
    backend = model.get_type()
    if backend == 'AppImage':
        from dylathleen.gems.appimage import INSTALLATION_DIR
        from dylathleen.gems.appimage.config import AppImageConfigManager
        from dylathleen.gems.appimage.launchers import AppImageTarget
        from dylathleen.gems.appimage.menu import name_for

        root = AppImageConfigManager().installation_root(INSTALLATION_DIR)
        image = AppImageTarget(model.install_id).executable(root)
        if image.parent != Path(model.install_dir):
            raise MenuError()
        return Target(backend, image, directories()[0] / name_for(model))
    if backend == 'bin':
        from dylathleen.gems.bin.client import BinRegistry
        entries = BinRegistry(model.system).read()['bins']
        path = Path(model.path)
        if (entries.get(model.key) != model.entry or not model.executable() or path.is_symlink()
                or path.stat().st_nlink != 1):
            raise MenuError()
        return Target(backend, path)

    _, entry = source_for(model, choice.menu)
    if backend == 'flatpak':
        path = _flatpak(model)
    elif backend == 'snap':
        from dylathleen.gems.snap import snap
        mount = snap._mount(model.name)
        if not mount:
            raise MenuError()
        root = mount.resolve() / model.name
        path = (root / 'current').resolve(strict=True)
        if path.parent != root or path.name != str(model.rev):
            raise MenuError()
    elif backend == 'debget':
        from dylathleen.gems.debget import catalogue
        path = Path(executable_path(entry.argv[0])).resolve(strict=True)
        if str(path) not in catalogue.installed_files(model.deb_name):
            raise MenuError()
    else:
        raise MenuError()
    return Target(backend, path, entry.path, entry.fields.get('StartupWMClass', ''))
