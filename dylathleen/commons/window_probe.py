"""Read-only XFCE/X11 probe. Run in an isolated interpreter, never load GTK in Qt."""
import ctypes as c
import json
import os
import re
import shutil
import sys
from pathlib import Path


class ProbeError(RuntimeError):
    """Only a fixed reason code crosses the process boundary."""


def local_display(value):
    """Only the implicit screen of a local X display is equivalent to .0."""
    if value and re.fullmatch(rb':[0-9]+(?:\.[0-9]+)?', value):
        return value.removesuffix(b'.0')


def check_profile(panel, current):
    display = local_display(current.get(b'DISPLAY'))
    if not display or local_display(panel.get(b'DISPLAY')) != display:
        raise ProbeError('display')
    if any(panel.get(k) != current.get(k) for k in
           (b'HOME', b'XDG_DATA_HOME', b'XDG_DATA_DIRS', b'XDG_CONFIG_HOME')):
        raise ProbeError('profile')


class Client(c.Structure):
    _fields_ = [('xid', c.c_ulong), ('mask', c.c_uint)]


class Value(c.Structure):
    _fields_ = [('client', Client), ('length', c.c_long), ('value', c.c_void_p)]


def client_pids(windows):
    # XRes 1.2 reports the local peer of the X connection, including when
    # _NET_WM_PID is absent, forged or relative to a sandbox PID namespace.
    xlib = c.CDLL('libX11.so.6')
    res = c.CDLL('libXRes.so.1')
    xlib.XOpenDisplay.restype = c.c_void_p
    display = c.c_void_p(xlib.XOpenDisplay(None))
    if not display:
        raise RuntimeError()
    res.XResGetClientPid.argtypes = [c.POINTER(Value)]
    try:
        for window in windows:
            client = Client(window.get_xid(), 2)  # XRES_CLIENT_ID_PID_MASK
            count = c.c_long()
            values = c.POINTER(Value)()
            res.XResQueryClientIds(display, 1, c.byref(client), c.byref(count), c.byref(values))
            try:
                yield res.XResGetClientPid(values) if count.value == 1 and values else -1
            finally:
                if values:
                    res.XResClientIdsDestroy(count, values)
    finally:
        xlib.XCloseDisplay(display)


def panel_context():
    import dbus

    bus = dbus.SessionBus()
    server = bus.get_object('org.freedesktop.DBus', '/org/freedesktop/DBus')
    pid = server.GetConnectionUnixProcessID('org.xfce.Panel', dbus_interface='org.freedesktop.DBus')
    proc = Path('/proc') / str(pid)
    if not (proc / 'exe').samefile('/usr/bin/xfce4-panel'):
        raise ProbeError('panel')
    env = dict(item.split(b'=', 1) for item in (proc / 'environ').read_bytes().split(b'\0') if b'=' in item)
    check_profile(env, os.environb)
    xfconf = dbus.Interface(bus.get_object('org.xfce.Xfconf', '/org/xfce/Xfconf'), 'org.xfce.Xfconf')

    def get(path):
        return xfconf.GetProperty('xfce4-panel', path)

    if not any(get(f'/plugins/plugin-{plugin}') == 'tasklist'
               for panel in get('/panels') for plugin in get(f'/panels/panel-{panel}/plugin-ids')):
        raise ProbeError('tasklist')
    # A bare "flatpak" in a pinned Exec is resolved by the panel, not by this helper.
    path = os.fsdecode(env.get(b'PATH', b''))
    if not all(os.path.isabs(part) for part in path.split(os.pathsep)):
        return False
    found = shutil.which('flatpak', path=path)
    return bool(found and found in ('/usr/bin/flatpak', '/bin/flatpak')
                and Path(found).resolve() == Path('/usr/bin/flatpak').resolve())


def inspect(name):
    import gi
    gi.require_version('GdkPixbuf', '2.0')
    gi.require_version('Gtk', '3.0')
    gi.require_version('Wnck', '3.0')
    from gi.repository import GdkPixbuf, Gtk, Wnck

    try:
        panel_flatpak = panel_context()
    except ProbeError:
        raise
    except Exception as error:
        raise ProbeError('panel') from error
    screen = Wnck.Screen.get_default()
    screen.force_update()
    windows = screen.get_windows()
    result = []
    try:
        pids = list(client_pids(windows))
    except (OSError, RuntimeError, AttributeError) as error:
        raise ProbeError('xres') from error
    for window, pid in zip(windows, pids):
        result.append(dict(pid=pid, xid=window.get_xid(), instance=window.get_class_instance_name(),
                           group=window.get_class_group_name(), fallback=window.get_icon_is_fallback(),
                           normal=window.get_window_type() == Wnck.WindowType.NORMAL and not window.is_skip_tasklist()))
    paths = {}
    if name:
        theme = Gtk.IconTheme.get_default()
        for size in (16, 32):
            info = theme.lookup_icon(name, size, Gtk.IconLookupFlags.FORCE_SIZE)
            if info is None:
                continue
            path = info.get_filename()
            paths[str(size)] = path
            data = Path(os.environ.get('XDG_DATA_HOME') or Path.home() / '.local/share')
            relative = f'hicolor/{size}x{size}/apps/{name}.png'
            if path in (str(data / 'icons' / relative), str(Path.home() / '.icons' / relative)):
                loaded = info.load_icon()
                original = GdkPixbuf.Pixbuf.new_from_file(path)
                if (loaded.get_width() != size or loaded.get_height() != size
                        or loaded.get_pixels() != original.get_pixels()):
                    raise ProbeError('theme')
    return dict(windows=result, paths=paths, panel_flatpak=panel_flatpak)


if __name__ == '__main__':
    try:
        print(json.dumps(inspect(sys.argv[1])))
    except ProbeError as error:
        print(json.dumps(dict(error=str(error))))
        sys.exit(1)
    except (ImportError, ValueError):
        print(json.dumps(dict(error='libraries')))
        sys.exit(1)
