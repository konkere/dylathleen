import argparse
from argparse import Namespace

from dylathleen.view.core.profile import get_profile


def read() -> Namespace:
    profile = get_profile()
    parser = argparse.ArgumentParser(prog=profile.command, description="GUI for Linux software management")
    parser.add_argument('-v', '--version', action='version', version=f'%(prog)s {profile.version}')
    parser.add_argument('--logs', action="store_true", help=f'It activates {profile.command} logs.')
    parser.add_argument('--offline', action="store_true", help='It assumes the internet connection is off')

    exclusive_args = parser.add_mutually_exclusive_group()
    parser.add_argument('--session-tray', action='store_true', help=argparse.SUPPRESS)
    parser.set_defaults(tray=False)
    if not profile.preview:
        exclusive_args.add_argument('--tray', action="store_true", help=f'If {profile.command} should be attached to the system tray.')
    exclusive_args.add_argument('--settings', action="store_true", help="Display only the settings panel")
    reset_help = 'Reset Preview settings and cache' if profile.preview else 'Remove all configuration and cache files'
    exclusive_args.add_argument('--reset', action="store_true", help=reset_help)

    parser.add_argument_group(exclusive_args)

    return parser.parse_args()
