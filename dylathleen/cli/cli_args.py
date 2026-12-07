import argparse
from argparse import Namespace

from dylathleen import __app_name__, __version__


def read() -> Namespace:
    parser = argparse.ArgumentParser(prog='{}-cli'.format(__app_name__), description="CLI for Linux software management")
    parser.add_argument('-v', '--version', action='version', version='%(prog)s {}'.format(__version__))

    sub_parsers = parser.add_subparsers(dest='command', help='commands')
    updates_parser = sub_parsers.add_parser('updates', help='List available software updates')
    updates_parser.add_argument('-f', '--format', help='Command output format. Default: %(default)s', choices=['text', 'json'], default='text')
    updates_parser.add_argument('--with-status', action='store_true', help='Include update check status in JSON output')

    updates_parser.add_argument('--system-snapshot', action='store_true', help='Read the system update snapshot without refreshing it')

    launch_parser = sub_parsers.add_parser('run-appimage', help='Launch a managed AppImage by its installation ID')
    launch_parser.add_argument('owner', type=int)
    launch_parser.add_argument('install_id')
    launch_parser.add_argument('arguments', nargs=argparse.REMAINDER)

    return parser.parse_args()
