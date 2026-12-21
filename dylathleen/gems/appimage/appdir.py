"""Resolve launcher and icon resources inside an already extracted AppDir."""
import os
import stat
from pathlib import Path

from dylathleen.commons.desktop_entry import unescape
from dylathleen.commons.icons import MAX_LOCAL_BYTES, confined_file, decode_with_format

_SIZES = ('scalable', '256x256', '128x128', '512x512', '128x128@2', '64x64@2', '1024x1024',
          '96x96', '64x64', '48x48', '32x32', '24x24', '16x16')
_FORMATS = ('svg', 'png', 'xpm')


def desktop_file(root: Path, name: str) -> Path:
    """Prefer the exported launcher. Keep support for older, nested-only bundles."""
    candidates = list(root.glob('*.desktop'))
    if not candidates:
        candidates = list((root / 'usr/share/applications').glob('*.desktop'))
    if not candidates:
        candidates = list(root.rglob('*.desktop'))
    if len(candidates) > 1:
        candidates = [p for p in candidates if p.stem.casefold() == name.casefold()]
    if len(candidates) != 1 or not confined_file(candidates[0], root):
        raise ValueError('Missing or ambiguous AppImage desktop entry')
    return candidates[0]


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
    if desktop.stem != icon:
        yield from _named_icons(root, desktop.stem)


def application_icon(root: Path, desktop: Path, icon: str):
    """Return only the checked bytes and detected format, including for a bare .DirIcon."""
    seen = set()
    for candidate in _candidates(root, desktop, unescape(icon)):
        source = confined_file(candidate, root)
        if not source or source in seen:
            continue
        seen.add(source)
        try:
            with os.fdopen(os.open(source, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), 'rb') as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_LOCAL_BYTES:
                    continue
                content = stream.read(MAX_LOCAL_BYTES + 1)
        except OSError:
            continue
        image, fmt = decode_with_format(content)
        if image is not None and fmt in _FORMATS:
            return content, fmt
