import re
import subprocess
from pathlib import Path

DEFAULT_MINUTES = 60
TIMER = 'dylathleen-refresh.timer'
DROP_IN = Path(f'/etc/systemd/system/{TIMER}.d/interval.conf')
SYSTEMCTL = '/usr/bin/systemctl'


def valid_minutes(minutes):
    return type(minutes) is int and (minutes == 0 or 5 <= minutes <= 10080)


def timer_state(action):
    return subprocess.run([SYSTEMCTL, action, TIMER], text=True, capture_output=True, timeout=5).stdout.strip()


def system_minutes():
    """The packaged timer is shared by every desktop account on a systemd host."""
    if not Path('/run/systemd/system').is_dir() or not Path(f'/lib/systemd/system/{TIMER}').is_file():
        return None
    state = timer_state('is-enabled')
    if state in {'disabled', 'masked', 'masked-runtime'}:
        return 0
    if state not in {'enabled', 'enabled-runtime'}:
        raise OSError(f'Could not determine the state of {TIMER}')
    try:
        override = DROP_IN.read_text()
    except FileNotFoundError:
        return DEFAULT_MINUTES
    match = re.search(r'^OnUnitActiveSec=([0-9]+)min$', override, re.M)
    if not match or not valid_minutes(int(match[1])):
        raise OSError(f'Could not read the interval of {TIMER}')
    return int(match[1])


def current_minutes():
    from dylathleen.view.core.config import CoreConfigManager
    minutes = system_minutes()
    return minutes if minutes is not None else CoreConfigManager(stable=True).local_update_interval()


def version_cache_seconds():
    try:
        # Keep a short coalescing window for interactive requests with scheduling disabled.
        return current_minutes() * 60 or 60
    except (OSError, ValueError, subprocess.SubprocessError):
        return DEFAULT_MINUTES * 60
