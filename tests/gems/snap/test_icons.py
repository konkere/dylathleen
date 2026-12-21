from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import Mock, patch

from requests import ReadTimeout

from dylathleen.commons.app_launch import LaunchState
from dylathleen.commons.desktop_entry import LaunchCommand
from dylathleen.gems.snap import snap
from dylathleen.gems.snap.model import SnapApplication
from dylathleen.gems.snap.snapd import LOCAL_TIMEOUT, SnapdClient


class SnapIconsTest(TestCase):
    def setUp(self):
        self.cancelled = Event()
        self.app = SnapApplication(name='player_work', rev='12', installed=True, app=True,
                                   icon_url='/v2/icons/player_work/icon')

    def test_only_exact_installed_instance_route_can_use_the_socket(self):
        self.assertTrue(self.app.get_local_icons().local_api)
        for value in ('/v2/icons/player/icon', '/v2/icons/player_work/icon?x',
                      '/v2/icons/player_work/icon/../../snaps', 'http://snapd/v2/icons/player_work/icon', None):
            self.app.icon_url = value
            self.assertFalse(self.app.get_local_icons().local_api)
        self.app.name = '../player'
        self.assertIsNone(self.app.get_local_icons())
        self.assertFalse(self.app.supports_disk_cache())
        self.assertIsNone(SnapApplication(name='player', icon_url='/v2/icons/player/icon').get_local_icons())

    def test_binary_response_has_no_redirects_and_enforces_stream_and_header_limits(self):
        client = SnapdClient(Mock())
        self.addCleanup(client.session.close)
        with patch.object(client.session, 'get') as get:
            self.assertIsNone(client.icon('../snaps', 3, self.cancelled))
            get.assert_not_called()
            response = get.return_value.__enter__.return_value
            response.headers = {}
            response.status_code = 302
            self.assertIsNone(client.icon('player_work', 3, self.cancelled))
            get.assert_called_once_with('http://snapd/v2/icons/player_work/icon', timeout=LOCAL_TIMEOUT,
                                        stream=True, allow_redirects=False)
            response.status_code = 200
            response.headers = {'Content-Length': '4'}
            self.assertIsNone(client.icon('player_work', 3, self.cancelled))
            response.iter_content.assert_not_called()
            response.headers = {}
            response.iter_content.return_value = [b'ab', b'cd']
            self.assertIsNone(client.icon('player_work', 3, self.cancelled))
            response.iter_content.return_value = [b'ab', b'c']
            self.assertEqual(b'abc', client.icon('player_work', 3, self.cancelled))
            get.side_effect = ReadTimeout
            self.assertIsNone(client.icon('player_work', 3, self.cancelled))
            self.cancelled.set()
            get.reset_mock()
            self.assertIsNone(client.icon('player_work', 3, self.cancelled))
            get.assert_not_called()

    def test_selected_command_and_revision_constrain_desktop_fallback(self):
        with TemporaryDirectory() as tmp, patch.object(snap, 'SNAP_MOUNTS', (Path(tmp),)):
            directory = Path(tmp) / 'player_work'
            active = directory / '12'
            active.mkdir(parents=True)
            (directory / 'current').symlink_to(active)
            fallback = active / 'meta/gui/icon.svg'
            fallback.parent.mkdir(parents=True)
            fallback.touch()
            own = active / 'edit.png'
            own.touch()
            foreign = Path(tmp) / 'outside.png'
            foreign.touch()
            (active / 'escape').symlink_to(foreign)
            desktop = Path(tmp) / 'applications/player_work_edit.desktop'
            desktop.parent.mkdir()

            def entry(instance='player_work', command='edit', filename='edit.png'):
                desktop.write_text(f'[Desktop Entry]\nType=Application\nX-SnapInstanceName={instance}\n'
                                   f'X-SnapAppName={command}\nIcon={directory}/current/{filename}\n')

            def candidates():
                return list(self.app.get_local_icons().candidates(1024, self.cancelled))

            with (patch('dylathleen.gems.snap.icons.DESKTOP_DIR', desktop.parent),
                  patch.object(SnapdClient, 'icon', return_value=None)):
                entry()
                self.assertEqual([fallback], candidates())
                launch = LaunchCommand(('snap', 'run', 'player_work.edit'), False, 'snap',
                                       str(desktop), selector='player_work.edit')
                self.app.launch_state = LaunchState(launch, None)
                self.assertEqual([own, fallback], candidates())
                entry(instance='player')
                self.assertEqual([fallback], candidates())
                entry(command='view')
                self.assertEqual([fallback], candidates())
                entry(filename='escape')
                self.assertEqual([fallback], candidates())
                self.app.rev = '13'
                self.assertEqual([], candidates())
