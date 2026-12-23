import os
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile

from dylathleen.api.paths import CACHE_DIR

TRAY_CHECK_FILE = f'{CACHE_DIR}/notify_tray'


def notify_tray():
    """Invalidate the shared report. Never follow a pre-existing marker symlink."""
    if '--offline' in sys.argv:
        return
    Path(CACHE_DIR).mkdir(exist_ok=True, parents=True)
    with NamedTemporaryFile(dir=CACHE_DIR, delete=False) as marker:
        os.replace(marker.name, TRAY_CHECK_FILE)
