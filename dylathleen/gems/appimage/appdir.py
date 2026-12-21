"""Resolve launcher and icon resources inside an already extracted AppDir."""
import configparser
import os
import stat
from dataclasses import dataclass
from itertools import islice
from pathlib import Path

from dylathleen.commons.desktop_entry import desktop_argv, unescape
from dylathleen.commons.icons import MAX_LOCAL_BYTES, confined_file, decode_with_format
from dylathleen.gems.appimage import util

_SIZES = ('scalable', '256x256', '128x128', '512x512', '128x128@2', '64x64@2', '1024x1024',
          '96x96', '64x64', '48x48', '32x32', '24x24', '16x16')
_FORMATS = ('svg', 'png', 'xpm')


def _read_file(source: Path, limit: int) -> bytes | None:
    try:
        with os.fdopen(os.open(source, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), 'rb') as stream:
            info = os.fstat(stream.fileno())
            if stat.S_ISREG(info.st_mode) and 0 < info.st_size <= limit:
                content = stream.read(limit + 1)
                if len(content) <= limit:
                    return content
    except (OSError, ValueError):
        return None


@dataclass(frozen=True)
class Launcher:
    content: str
    desktop: Path | None = None
    icon: str = ''


def _read_launcher(root, path, name, image):
    source = confined_file(path, root)
    if not source or not (data := _read_file(source, 256 * 1024)) or b'\0' in data:
        return
    fields = configparser.ConfigParser(interpolation=None, delimiters=('=',))
    fields.optionxform = str
    try:
        text = data.decode('utf-8-sig').replace('\r\n', '\n').replace('\r', '\n')
        fields.read_string(text)
    except (configparser.Error, UnicodeError):
        return
    if fields.defaults() or 'Desktop Entry' not in fields:
        return
    entry = fields['Desktop Entry']
    if (entry.get('Type') != 'Application' or not entry.get('Name', '').strip()
            or any(entry.get(key) == 'true' for key in ('Hidden', 'NoDisplay'))):
        return
    icon = entry.get('Icon', '')
    try:
        # A rewrite can discard arguments. Check the original field as well as
        # the final command that will be installed in the user's menu.
        desktop_argv(entry.get('Exec', ''), entry['Name'], icon, path)
        content = util.replace_desktop_entry_exec_command(text, name, str(image))
        fields.clear()
        fields.read_string(content)
        entry = fields['Desktop Entry']
        argv = desktop_argv(entry.get('Exec', ''), entry['Name'], icon, path)
    except (ValueError, KeyError, configparser.Error):
        return
    if argv[0] == str(image):
        return Launcher(content, path, icon)


def launcher(root: Path, name: str, image: Path) -> Launcher:
    """Keep an unambiguous bundle launcher or launch the installed image directly."""
    try:
        paths = (list(root.glob('*.desktop')) or list((root / 'usr/share/applications').glob('*.desktop'))
                 or list(root.rglob('*.desktop')))
    except (OSError, RecursionError):
        paths = []
    # Two usable launchers of the same priority are already ambiguous.
    for matching in (True, False):
        candidates = (_read_launcher(root, path, name, image) for path in paths
                      if (path.stem.casefold() == name.casefold()) == matching)
        usable = list(islice(filter(None, candidates), 2))
        if len(usable) == 1:
            return usable[0]
        if usable:
            break

    label = util.desktop_string(' '.join(name.replace('\0', ' ').split()) or image.stem)
    return Launcher(f'[Desktop Entry]\nType=Application\nName={label}\nExec={util.desktop_exec(image)}\nTerminal=false\n')


def _named_icons(root, name):
    path = Path(name)
    if not path.name or '..' in path.parts or any(ord(c) < 32 for c in name):
        return
    # Absolute desktop paths refer to the bundle's filesystem, never the host.
    if path.is_absolute():
        path = path.relative_to(path.anchor)
    names = (path,) if path.suffix.lower()[1:] in _FORMATS else tuple(Path(f'{path}.{ext}') for ext in _FORMATS)
    for filename in names:
        yield root / filename
    if path.parent != Path('.'):
        return
    share = root / 'usr/share'
    for size in _SIZES:
        for filename in names:
            yield share / 'icons/hicolor' / size / 'apps' / filename
    for filename in names:
        yield share / 'pixmaps' / filename


def _candidates(root, desktop, icon):
    if icon:
        yield from _named_icons(root, icon)
    yield root / '.DirIcon'
    if desktop and desktop.stem != icon:
        yield from _named_icons(root, desktop.stem)


def _read_icon(source):
    if content := _read_file(source, MAX_LOCAL_BYTES):
        image, fmt = decode_with_format(content)
        if image is not None and fmt in _FORMATS:
            return content, fmt


def usable_previous_icon(directory: Path, path: str | None) -> bool:
    if not isinstance(path, str) or not path:
        return False
    previous = Path(path)
    return (previous.parent == directory and confined_file(previous, directory) == previous
            and _read_icon(previous) is not None)


def application_icon(root: Path, desktop: Path | None, icon: str):
    """Return only the checked bytes and detected format, including for a bare .DirIcon."""
    seen = set()
    for candidate in _candidates(root, desktop, unescape(icon)):
        source = confined_file(candidate, root)
        if not source or source in seen:
            continue
        seen.add(source)
        if result := _read_icon(source):
            return result
