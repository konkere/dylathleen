import fcntl
import json
import os
import socket
import sys
import time
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from dylathleen.commons.icon_choices import IconChoices
from dylathleen.session.ipc import Scope, identity
from dylathleen.session.service import Session, hidden
from dylathleen.session.updates import Check, read_state
from dylathleen.view.core.config import CoreConfigManager
from dylathleen.view.core.tray_client import notify_tray


class SessionTest(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.marker = self.root / 'notify_tray'
        for change in (patch.dict(os.environ, HOME=tmp.name, XDG_RUNTIME_DIR=tmp.name,
                                  DISPLAY=':70', XDG_CONFIG_HOME=tmp.name),
                       patch('dylathleen.view.core.config.FILE_PATH', str(self.root / 'config.yml')),
                       patch('dylathleen.view.core.tray_client.CACHE_DIR', tmp.name),
                       patch('dylathleen.view.core.tray_client.TRAY_CHECK_FILE', str(self.marker)),
                       patch('dylathleen.session.updates.TRAY_CHECK_FILE', str(self.marker))):
            change.start()
            self.addCleanup(change.stop)

    def test_existing_interval_and_tray_icons_do_not_grant_autostart(self):
        config = CoreConfigManager()
        config.save_config(dict(updates=dict(periodic_interval=35), ui=dict(tray=dict(default_icon='demo')),
                                system=dict(notifications=False), custom=41))
        original = Path(config.file_path).read_bytes()
        prefs = config.get_config()
        self.assertEqual({'tray': False, 'icons': True, 'updates': 'legacy'}, prefs['background'])
        self.assertEqual(original, Path(config.file_path).read_bytes())
        self.assertEqual(35, prefs['updates']['periodic_interval'])
        self.assertEqual('demo', prefs['ui']['tray']['default_icon'])
        self.assertFalse(prefs['system']['notifications'])
        self.assertEqual(41, prefs['custom'])
        for value in (1, 'true', [], None):
            config.save_config(dict(background=dict(updates=value)))
            self.assertIs(False, config.get_config()['background']['updates'])

    @patch('dylathleen.session.service.legacy_running', return_value=False)
    @patch('dylathleen.session.service.launch')
    def test_independent_activation_and_network_consent(self, launch, legacy):
        for icons in (False, True):
            for tray in (False, True):
                for policy in ('legacy', False, True):
                    for role in (None, b'tray', b'auto', b'offline'):
                        with self.subTest(icons=icons, tray=tray, policy=policy, role=role):
                            owner = Mock(allowed=True, background=True, offline=False, auto=False, awaiting_tray=False,
                                         peers={1: (None, role)} if role else {},
                                         prefs=dict(icons=icons, tray=tray, updates=policy))
                            launch.reset_mock()
                            Session.configure(owner)
                            self.assertEqual(tray and not role, launch.called)
                            self.assertEqual(role != b'offline' and (policy is True or
                                             (policy == 'legacy' and role == b'tray')), owner.checks)
                            owner.offline = True
                            Session.configure(owner)
                            self.assertFalse(owner.checks)
        owner.background = owner.offline = owner.auto = False
        owner.peers.clear()
        launch.reset_mock()
        Session.configure(owner)
        self.assertFalse(owner.checks)
        launch.assert_not_called()
        owner.background = True
        legacy.return_value = True
        Session.configure(owner)
        self.assertFalse(owner.checks)
        launch.assert_not_called()

    def test_respect_user_override(self):
        path = self.root / 'autostart/dylathleen-session.desktop'
        path.parent.mkdir()
        self.assertFalse(hidden())
        path.write_text('[Desktop Entry]\nHidden=true\n')
        self.assertTrue(hidden())
        self.assertEqual('[Desktop Entry]\nHidden=true\n', path.read_text())

    def test_session_lock_is_per_screen_and_profile_lock_is_shared(self):
        owner = Scope()
        with owner.lock('core'):
            with patch.dict(os.environ, DISPLAY=':70.0'):
                self.assertIsNone(Scope().lock('core'))
            for field in (dict(DISPLAY=':70.1'), dict(DISPLAY=':71'), dict(XDG_SESSION_ID='other-session')):
                with patch.dict(os.environ, **field):
                    other = Scope()
                    self.assertNotEqual(owner.address, other.address)
                    self.assertEqual(owner.directory, other.directory)
                    with other.lock('core'):
                        pass
        with self.assertRaises(ValueError):
            identity({b'DISPLAY': b'host:0'})
        self.root.chmod(0o755)
        with self.assertRaises(ValueError):
            Scope()

    def test_peer_on_another_display_is_rejected(self):
        left, right = socket.socketpair()
        with left, right, patch.dict(os.environ, DISPLAY=':987654'):
            self.assertFalse(Scope().matches(left))

    def test_gtk_journal_only_affects_demand_without_active_choices(self):
        core = Session.__new__(Session)
        core.dirty, core.reload = set(), Mock()
        core.windows = Mock(choices={'key': 'digest'})
        core.changed({'journal'})
        self.assertFalse(core.dirty)
        core.changed({'journal', 'icons'})
        self.assertEqual({'icons'}, core.dirty)
        core.dirty.clear()
        core.windows = None
        core.changed({'journal'})
        self.assertEqual({'icons'}, core.dirty)

    def test_demand_does_not_create_files_recover_or_wait_for_writer(self):
        store = IconChoices()
        store.directory = self.root / 'app/icons'
        self.assertFalse(store.needs_session())
        self.assertFalse(store.directory.exists())
        with store._directory(create=True, write=True) as fd:
            with self.assertRaises(BlockingIOError):
                store.needs_session()
            store._publish(fd, {'_menu_pending': {}})
        self.assertFalse(store.needs_session())
        key = 'demo'
        journal = store.directory / ('.window-' + sha256(key.encode()).hexdigest() + '.json')
        journal.write_text(json.dumps(dict(key=key, pending={})))
        self.assertTrue(store.needs_session())
        journal.unlink()
        self.assertFalse(store.needs_session())
        with store._directory(write=True) as fd:
            store._publish(fd, {key: dict(source='local', location='file', digest='a' * 64)})
        self.assertTrue(store.needs_session())

    def test_atomic_marker_replaces_link_without_writing_target_and_respects_offline(self):
        original = self.root / 'original'
        original.write_text('safe')
        self.marker.symlink_to(original)
        with patch.object(sys, 'argv', ['gui', '--offline']):
            notify_tray()
        self.assertTrue(self.marker.is_symlink())
        with patch.object(sys, 'argv', ['gui']):
            notify_tray()
        self.assertFalse(self.marker.is_symlink())
        self.assertEqual('safe', original.read_text())

    @patch('dylathleen.session.updates.current_minutes', return_value=60)
    @patch('dylathleen.session.updates.list_updates', return_value=([], False, False))
    def test_coalesce_timer_committed_marker_and_manual_request(self, cli, interval):
        self.marker.touch()
        with (self.root / 'updates.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            joining = Check(self.root, 0)
            joining.run()
            self.assertTrue(joining.busy)
            cli.assert_not_called()
            self.assertTrue(self.marker.exists())
        Check(self.root, 0).run()
        Check(self.root, 0).run()
        Check(self.root).run()
        self.assertEqual(1, cli.call_count)
        self.assertFalse(self.marker.exists())
        state = read_state(self.root / 'report.json')
        self.assertEqual(1, state['generation'])
        with patch('dylathleen.session.updates.time.monotonic', return_value=time.monotonic() + 3601):
            Check(self.root).run()
            Check(self.root).run()
        self.assertEqual(2, cli.call_count)

    @patch('dylathleen.session.updates.current_minutes', return_value=60)
    @patch('dylathleen.session.updates.list_updates')
    def test_invalidation_during_check_requests_only_one_followup(self, cli, interval):
        def invalidate(*args, **kwargs):
            for _ in range(5):
                self.marker.touch()
            return [], False, False

        cli.side_effect = invalidate
        initial = Check(self.root)
        initial.run()
        self.assertTrue(initial.retry_marker)
        cli.side_effect = None
        cli.return_value = ([], False, False)
        for _ in range(3):
            Check(self.root).run()
        self.assertEqual(2, cli.call_count)

    @patch('dylathleen.session.updates.current_minutes', return_value=0)
    @patch('dylathleen.session.updates.list_updates', return_value=([], False, False))
    def test_zero_disables_marker_and_timer_but_allows_manual_check(self, cli, interval):
        self.marker.touch()
        job = Check(self.root)
        job.run()
        self.assertIsNone(job.delay)
        cli.assert_not_called()
        Check(self.root, 0).run()
        cli.assert_called_once()
