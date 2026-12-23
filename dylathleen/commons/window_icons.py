"""Project a confirmed personal choice onto an unambiguous XFCE tasklist fallback."""
import json
import logging
import os
import re
import stat
import subprocess
from dataclasses import asdict, dataclass
from hashlib import sha256
from pathlib import Path

from dylathleen.commons import menu_icons
from dylathleen.commons.desktop_entry import unescape
from dylathleen.commons.icon_choices import icon_key, _read
from dylathleen.commons.icons import decode, MAX_LOCAL_BYTES
from dylathleen.commons.menu_entries import directories, LIMIT, MenuError
from dylathleen.commons.menu_files import read_at
from dylathleen.commons.window_files import DirectoryError, folder, INSTANCE, Overrides, SIZES, theme, themes
from dylathleen.commons.window_probe import local_display
from dylathleen.commons.window_target import identify, same_launcher


@dataclass(frozen=True)
class Issue:
    code: str
    path: Path
    details: str = ''


def _ready(current):
    if current.root == theme():
        return 'ready'
    blocked = current.shared
    if blocked:
        return Issue('alternate', current.root, f'{blocked.path} ({blocked.details})')
    return Issue('alternate', current.root)


class Limited(ValueError):
    def __init__(self, code, path=None):
        super().__init__(code)
        self.status = Issue(code, path) if path else code


def probe(name=''):
    if (os.getenv('XDG_SESSION_TYPE') != 'x11' or 'XFCE' not in os.getenv('XDG_CURRENT_DESKTOP', '').split(':')
            or not os.getenv('DBUS_SESSION_BUS_ADDRESS')):
        raise Limited('session')
    if not local_display(os.environb.get(b'DISPLAY')):
        raise Limited('display')
    try:
        result = subprocess.check_output(['/usr/bin/python3', '-I', str(Path(__file__).with_name('window_probe.py')),
                                          name], env=dict(os.environ, GDK_BACKEND='x11', NO_AT_BRIDGE='1'),
                                         stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=4)
        return json.loads(result)
    except subprocess.CalledProcessError as error:
        try:
            reason = json.loads(error.output)['error']
        except (ValueError, KeyError, TypeError):
            reason = None
        if reason not in ('display', 'profile', 'panel', 'tasklist', 'libraries', 'xres', 'theme'):
            reason = 'session'
        raise Limited(reason) from error
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        raise Limited('session') from error


def aliases(model, *, include_label=True):
    names = (model.id, getattr(model, 'deb_name', None))
    if include_label or model.get_type() != 'flatpak':
        names += (model.name,)
    result = {name.casefold() for name in names if isinstance(name, str) and name}
    if model.get_type() == 'flatpak' and model.id:
        result.add(model.id.rsplit('.', 1)[-1].casefold())
    return result


def _instance(target, windows, previous, candidates, *, closed_only=False):
    # A name only narrows the search. Never inspect unrelated applications'
    # process environments while waiting for an AppImage.
    possible = [w for w in windows if w['normal'] and (w['instance'] or '').casefold() in candidates]
    if any(w['pid'] <= 0 for w in possible):
        raise Limited('xres')
    matches = [w for w in possible if target.owns(w['pid'])]
    # An exported launcher can start a differently named binary. Check the
    # actual XRes client's executable and deployment on every observation.
    for w in windows:
        if (w['normal'] and w not in possible and INSTANCE.fullmatch(w['instance'] or '')
                and '..' not in w['instance'] and target.matches_binary(w) and target.owns(w['pid'])):
            matches.append(w)
    if not matches:
        if possible:
            raise Limited('identity')
        if not previous:
            raise Limited('waiting')
        if any(w['instance'] == previous for w in windows):
            raise Limited('shared')
        if previous.casefold() not in candidates and not target.binary(previous):
            raise Limited('identity')
        return previous
    window = matches[0]
    name = window['instance']
    if (not INSTANCE.fullmatch(name or '') or '..' in name or not window['group']
            or target.startup and target.startup not in (name, window['group'])):
        raise Limited('identity')
    if previous and previous != name:
        raise Limited('identity')
    if (len(matches) != 1 or
            any(other != window and (other['instance'] == name or other['group'] == window['group'])
                for other in windows)):
        raise Limited('shared')
    if not window['fallback']:
        raise Limited('native')
    if closed_only:
        # A window appeared since the session snapshot. Let its owner decide.
        raise Limited('blocked')
    return name


_FIELD = re.compile(r'^\s*(Icon(?:\[[^]]+\])?|StartupWMClass)\s*=\s*(.*?)\s*$', re.M)


def _scan_entry(path):
    # This is a veto list, never a trusted source for a command or a copy.
    # Older private profiles can contain unrelated world-writable launchers.
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK), 'rb') as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode) or not 0 < before.st_size <= LIMIT:
            raise Limited('shared')
        data = stream.read(LIMIT + 1)
        if (len(data) != before.st_size or b'\0' in data
                or before.st_ctime_ns != os.fstat(stream.fileno()).st_ctime_ns):
            raise Limited('shared')
        return data


def _consumers(name, target, choice, *, panel_flatpak=False):
    roots = directories()
    config = Path(os.getenv('XDG_CONFIG_HOME') or Path.home() / '.config')
    allowed = {target.desktop}
    if choice.menu:
        if menu_icons.status(choice):
            raise Limited('conflict')
        allowed.add(roots[0] / choice.menu['name'])
    if not config.is_absolute():
        raise Limited('scan', config)
    claimed = {name.casefold(), target.startup.casefold()} - {''}
    icons = {name + suffix for suffix in ('', '.png', '.svg', '.xpm')}
    icons.update(str(folder(size, root) / (name + '.png')) for root in themes() for size in SIZES)
    for root, path, data in desktop_entries(roots, config):
        fields = _FIELD.findall(data.decode())
        for field, raw in fields:
            value = unescape(raw)
            if field == 'StartupWMClass':
                if value.casefold() in claimed and path not in allowed:
                    try:
                        if (sum(key == 'StartupWMClass' for key, _ in fields) == 1
                                and same_launcher(path, data, target, panel=root == config / 'xfce4/panel',
                                                  panel_flatpak=panel_flatpak)):
                            continue
                    except Exception:
                        logging.getLogger(__name__).debug('Unverified secondary launcher', exc_info=True)
                    raise Limited('launcher', path)
            elif value in icons:
                raise Limited('consumer', path)


def desktop_entries(roots, config):
    """Include nested desktop IDs, pinned copies and actions when checking for other users."""
    for root in (*roots, config / 'xfce4/panel', Path.home() / 'Desktop'):
        def failed(error):
            if not isinstance(error, FileNotFoundError):
                raise Limited('scan', root) from error

        for parent, subdirs, files in os.walk(root, onerror=failed):
            if any((Path(parent) / sub).is_symlink() for sub in subdirs):
                raise Limited('scan', Path(parent))
            for entry in files:
                if not entry.endswith('.desktop'):
                    continue
                path = Path(parent) / entry
                try:
                    data = _scan_entry(path)
                    data.decode()
                except (OSError, ValueError) as error:
                    raise Limited('scan', path) from error
                yield root, path, data


def _user_png(path):
    base = path.parent
    if not base.is_relative_to(Path.home()) or base.resolve(strict=True) != base:
        raise Limited('userfile', path)
    fd = os.open(base, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        stamp, data = read_at(fd, path.name, MAX_LOCAL_BYTES)
    finally:
        os.close(fd)
    image = decode(data) if data and data.startswith(b'\x89PNG\r\n\x1a\n') else None
    if image is None:
        raise Limited('userfile', path)
    return stamp, image


def snap_fallback(model, choice):
    """Offer the actual unthemed GTK fallback for a verified Snap desktop and binary."""
    target = identify(model, choice)
    name = target.label
    if (target.backend != 'snap' or not INSTANCE.fullmatch(name) or '..' in name
            or not target.binary(name)):
        return
    paths = probe(name)['paths']
    for base in (Path.home() / '.icons', theme().parent):
        path = base / (name + '.png')
        if all(paths.get(size) == str(path) for size in SIZES):
            return path, _user_png(path)[1]


def _user_icon(name, expected):
    """Fingerprint a single unthemed fallback. It never becomes a managed file."""
    original = None
    for base in (Path.home() / '.icons', theme().parent):
        for suffix in ('.png', '.svg', '.xpm'):
            path = base / (name + suffix)
            try:
                path.lstat()
            except FileNotFoundError:
                continue
            except OSError as error:
                raise Limited('userfile', path) from error
            try:
                if original or suffix != '.png':
                    raise Limited('userfile', path)
                original = (path, _user_png(path)[0])
            except (OSError, MenuError, RuntimeError) as error:
                raise Limited('userfile', path) from error
        for path in (base / 'hicolor').glob(f'*/*/{name}.*'):
            if str(path) not in expected.values():
                raise Limited('theme', path)
    return original


def _priority(name, paths, current):
    expected = {size: str(folder(size, current.root) / (name + '.png')) for size in current.files}
    original = _user_icon(name, expected)
    if original:
        # Before publication GTK must actually use this fallback at each unowned size.
        for size in SIZES:
            expected.setdefault(size, str(original[0]))
    for size, path in paths.items():
        if size in expected:
            if path != expected[size]:
                raise Limited('theme', Path(path) if path else None)
        elif (not path or Path(path).is_symlink() or not Path(path).is_file()
              or Path(path).parent not in (Path('/usr/share/pixmaps'), Path('/usr/local/share/pixmaps'))):
            raise Limited('theme', Path(path) if path else None)
    if not expected.keys() <= paths.keys():
        raise Limited('theme')
    return original


def _current(store, fd, key, choice):
    if store._index(fd).get(key) != (asdict(choice) if choice else None):
        return False
    if choice and sha256(_read(fd, choice.filename, MAX_LOCAL_BYTES)).hexdigest() != choice.digest:
        raise Limited('conflict')
    return True


def sync(store, model, *, snapshot=None, neighbours=(), cancelled=None, reset_only=False, closed=None):
    """Do the expensive discovery outside the store lock. Never replay a stale request."""
    key = icon_key(model)
    if not key:
        return 'identity'
    try:
        choice, image = store.load(key)
        if choice and (reset_only or (closed is not None and closed.digest != choice.digest)):
            return 'blocked'
        with store._directory(write=True) as fd:
            if fd is None or not _current(store, fd, key, choice):
                return
            old = Overrides(fd, key)
            if not choice:
                name = old.instance if old.files else None
                old.withdraw()
            else:
                name = None
                previous = old.instance if old.files else None
        if not choice:
            if name:
                try:
                    if any(str(old.root) + '/' in (p or '') for p in probe(name)['paths'].values()):
                        return 'theme'
                except Limited:
                    pass
            return
        try:
            windows = (snapshot or probe())['windows']
            target = identify(model, choice)
            binding = target.binding
            if previous and binding != old.data.get('binding'):
                raise Limited('identity')
            old.verify()
            candidates = (aliases(model) | {target.startup.casefold()}) - {''}
            closed_only = closed is not None
            name = _instance(target, windows, previous, candidates, closed_only=closed_only)
            state = probe(name)
            _consumers(name, target, choice, panel_flatpak=state.get('panel_flatpak', False))
            # Flatpak labels can be shared by unrelated apps. Always check the
            # observed instance against every neighbour alias, including labels.
            if name.casefold() in neighbours or aliases(model, include_label=False).intersection(neighbours):
                raise Limited('multiple')
            if (_instance(target, state['windows'], previous, candidates, closed_only=closed_only) != name
                    or identify(model, choice) != target
                    or target.binding != binding):
                raise Limited('identity')
            original = _priority(name, state['paths'], old)
            reason = None
        except DirectoryError:
            raise
        except Limited as error:
            reason = error.status
        except MenuError as error:
            reason = 'multiple' if error.reason == 'multiple' else 'identity'
        except Exception:
            logging.getLogger(__name__).debug('Window identity unavailable', exc_info=True)
            reason = 'identity'
        with store._directory(write=True) as fd:
            if fd is None or not _current(store, fd, key, choice):
                return
            current = Overrides(fd, key)
            if current.data != old.data or (cancelled and cancelled.is_set()):
                return
            if reason:
                if current.files:
                    current.withdraw()
                return reason
            if closed is not None and not closed.confirm(key):
                return 'blocked'
            try:
                if len(current.files) == len(SIZES) and current.data.get('digest') == choice.digest:
                    current.verify()
                    return _ready(current)
                current.publish(name, binding, choice.digest, image)
                after = probe(name)
                fallback = _priority(name, after['paths'], current)
                if original != fallback:
                    raise Limited('changed', (original or fallback)[0])
                if _instance(target, after['windows'], name, candidates, closed_only=closed_only) != name:
                    raise Limited('identity')
                _consumers(name, target, choice, panel_flatpak=after.get('panel_flatpak', False))
                if closed is not None and not closed.confirm(key):
                    raise Limited('blocked')
                if cancelled and cancelled.is_set():
                    current.withdraw()
                    return
                current.verify()
                return _ready(current)
            except Exception:
                current.withdraw()
                raise
    except Limited as error:
        return error.status
    except DirectoryError as error:
        return Issue(error.reason, error.path, error.details)
    except Exception:
        logging.getLogger(__name__).debug('Could not verify window icon files', exc_info=True)
        return 'conflict'


def pending(store, models):
    """Include interrupted resets even though they no longer have a personal choice."""
    from dylathleen.commons.window_files import journal

    with store._directory() as fd:
        if fd is None:
            return set()
        index = store._index(fd)
        journals = {path for path in os.listdir(fd) if path.startswith('.window-')}
        return {key for key in models if key in index or journals and journal(key) in journals}
