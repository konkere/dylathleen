"""One persistent icon location shared by the GUI and session owner."""
import fcntl
import os
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path

import yaml

from dylathleen.view.core.config import CoreConfigManager

JOURNAL = '.harbor-move.json'


def root(config):
    value = config.get('harbor')
    if value is None:
        return Path.home() / '.dylathleen'
    if not isinstance(value, str) or any(ord(c) < 32 for c in value):
        raise ValueError('Invalid Harbor directory')
    path = Path(value)
    if not path.is_absolute() or '..' in path.parts or path in (Path('/'), Path.home()):
        raise ValueError('Invalid Harbor directory')
    return path


@lru_cache(maxsize=4)
def _configured(path, identity):
    # The settings writer replaces the file atomically. Cache only the path,
    # never the remaining settings or a missing default computed under HOME.
    with path.open(encoding='utf-8') as stream:
        try:
            config = yaml.safe_load(stream) or {}
        except yaml.YAMLError as error:
            raise ValueError('Invalid configuration') from error
    if not isinstance(config, dict):
        raise ValueError('Invalid configuration')
    return config.get('harbor')


def current():
    path = Path(CoreConfigManager().file_path)
    try:
        info = path.stat()
        value = _configured(path, (info.st_dev, info.st_ino, info.st_ctime_ns))
    except FileNotFoundError:
        value = None
    return root({'harbor': value})


@contextmanager
def guard(*, move=False, create=False, blocking=True):
    """Lock the stable config directory across a change of icon directory inode."""
    folder = Path(CoreConfigManager().file_path).parent
    if move or create:
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        fd = os.open(folder, os.O_DIRECTORY | os.O_NOFOLLOW)
    except FileNotFoundError:
        # Pure reads of an unused installation must not create configuration.
        yield None
        return
    try:
        mode = fcntl.LOCK_EX if move else fcntl.LOCK_SH
        fcntl.flock(fd, mode if blocking else mode | fcntl.LOCK_NB)
        if not move:
            try:
                os.stat(JOURNAL, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                raise BlockingIOError('Harbor relocation pending')
        yield fd
    finally:
        os.close(fd)
