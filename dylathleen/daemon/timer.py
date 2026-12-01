import logging
import subprocess

from dylathleen.commons.update_schedule import DEFAULT_MINUTES, DROP_IN, SYSTEMCTL, TIMER, timer_state
from dylathleen.gems.debget.privileged import atomic_file, secure


def _systemctl(*args):
    subprocess.run([SYSTEMCTL, *args], check=True, timeout=30)


def configure(minutes):
    """Update timer files and restore the old configuration on systemctl failure."""
    dropin = DROP_IN
    previous = dropin.read_text() if secure(dropin, missing=True) else None
    enabled = timer_state('is-enabled')
    active = timer_state('is-active')
    if enabled not in {'enabled', 'disabled'} or active not in {'active', 'inactive', 'failed'}:
        raise OSError(f'Cannot configure {TIMER} in state {enabled}/{active}')

    def write_override(contents):
        if contents is None:
            dropin.unlink(missing_ok=True)
        else:
            dropin.parent.mkdir(mode=0o755, exist_ok=True)
            secure(dropin.parent, directory=True)
            atomic_file(dropin, contents)

    try:
        if not minutes:
            _systemctl('disable', '--now', TIMER)
            return
        override = (None if minutes == DEFAULT_MINUTES else
                    f'[Timer]\nOnCalendar=\nOnBootSec=5min\nOnUnitActiveSec={minutes}min\n')
        write_override(override)
        _systemctl('daemon-reload')
        _systemctl('enable', TIMER)
        _systemctl('restart', TIMER)
    except (OSError, subprocess.SubprocessError):
        try:
            write_override(previous)
            _systemctl('daemon-reload')
            _systemctl('enable' if enabled == 'enabled' else 'disable', TIMER)
            _systemctl('restart' if active == 'active' else 'stop', TIMER)
        except (OSError, subprocess.SubprocessError):
            logging.getLogger(__name__).exception('Failed to restore %s', TIMER)
        raise
