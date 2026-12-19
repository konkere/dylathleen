"""One-time, per-user import from the discontinued standalone desktop Preview."""
import fcntl
import json
import logging
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

import yaml

from dylathleen.api.paths import SHARED_FILES_DIR
from dylathleen.commons.config import save_yaml_atomically
from dylathleen.stylesheet import LEGACY_THEMES, WORKSPACE_PALETTES, workspace_theme_key
from dylathleen.view.core.profile import _xdg_dir, get_profile


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        try:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(stream.name, path)
        finally:
            Path(stream.name).unlink(missing_ok=True)


def _appearance(source):
    ui = source.get('ui') if isinstance(source, dict) else None
    if not isinstance(ui, dict):
        return {}
    values = {key: ui[key] for key in ('hdpi', 'auto_scale') if isinstance(ui.get(key), bool)}
    theme = ui.get('theme')
    if isinstance(theme, str) and (theme in WORKSPACE_PALETTES or theme in LEGACY_THEMES):
        values['theme'] = workspace_theme_key(theme)
    if 'font_family' in ui and (ui['font_family'] is None or isinstance(ui['font_family'], str)):
        values['font_family'] = ui['font_family']
    if 'font_style' in ui and (ui['font_style'] is None or isinstance(ui['font_style'], str)):
        values['font_style'] = ui['font_style']
    size = ui.get('font_size')
    if 'font_size' in ui and (size is None or (type(size) in (float, int) and 0 < size <= 512)):
        values['font_size'] = size
    scale = ui.get('scale_factor')
    if type(scale) in (float, int) and 1 <= scale <= 4:
        values['scale_factor'] = scale
    table = ui.get('table')
    if isinstance(table, dict) and type(table.get('max_displayed')) is int and table['max_displayed'] > 0:
        values['table'] = {'max_displayed': table['max_displayed']}
    return values


def _import_config(source, target):
    if not source.is_file() or source.is_symlink() or target.is_symlink():
        return
    try:
        values = _appearance(yaml.safe_load(source.read_bytes()))
    except (ValueError, yaml.YAMLError, RecursionError):
        logging.warning('Ignoring malformed Preview settings')
        return
    if not values:
        return
    before = target.read_bytes() if target.exists() else None
    config = yaml.safe_load(before) if before else {}
    if not isinstance(config, dict) or not isinstance(config.get('ui', {}), dict):
        raise ValueError('Invalid stable configuration')
    if 'table' in values:
        values['table'] = {**config.get('ui', {}).get('table', {}), **values['table']}
    config['ui'] = {**config.get('ui', {}), **values}
    save_yaml_atomically(target, config)


def migrate_preview(*, reset=False):
    profile = get_profile()
    if profile.preview or os.geteuid() == 0:
        return
    # Keep the marker outside the resettable configuration and cache directories.
    state = Path(SHARED_FILES_DIR) / 'preview-migration-v1'
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (state / 'lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        done = state / 'done'
        if done.exists():
            return
        if not reset:
            source = _xdg_dir('XDG_CONFIG_HOME', '.config') / 'dylathleen-preview'
            cache = _xdg_dir('XDG_CACHE_HOME', '.cache') / 'dylathleen-preview'
            # Startup normalizes even a stable-only configuration. Preserve its exact bytes.
            config = profile.config_dir / 'config.yml'
            backup = state / config.name
            if config.is_file() and not config.is_symlink() and not backup.exists():
                _write(backup, config.read_bytes())
            windows = source / 'windows.ini'
            target = profile.config_dir / 'windows.ini'
            if windows.is_file() and not windows.is_symlink() and not target.is_symlink():
                if target.exists() and not (state / 'windows.ini').exists():
                    _write(state / 'windows.ini', target.read_bytes())
                _write(target, windows.read_bytes())
            snapshot = cache / 'installed-v1.json'
            if snapshot.is_file() and not snapshot.is_symlink():
                from dylathleen.view.qt.inventory_snapshot import read_inventory
                rows = read_inventory(snapshot)
                if rows is not None and not (profile.cache_dir / snapshot.name).exists():
                    _write(profile.cache_dir / snapshot.name, json.dumps(rows).encode())
            _import_config(source / config.name, config)
        _write(done, b'1\n')
