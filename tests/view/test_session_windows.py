import json
import struct
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from dylathleen.session.feedback import Blocked, choice_token, token
from dylathleen.session.windows import CLIENTS, DESTROY, MAP, PROPERTY, STATE, TYPE, WM, Windows, inspect
from dylathleen.session.x11 import ATOMS, Unavailable

KEY = '[1,"snap","demo","store","id"]'
PROOF = dict(key=KEY, pid=42, start=763, digest='a' * 64)


class WindowTest(TestCase):
    def setUp(self):
        self.props = {(1, WM): (2,), (2, WM): (2,), (1, CLIENTS): (3, 4),
                      (3, 'WM_CLASS'): b'demo\0Demo\0', (4, 'WM_CLASS'): b'demo\0Demo\0'}
        self.x = Mock(root=1, atoms={name: i for i, name in enumerate(ATOMS, 1)}, xres=True)
        self.x.prop.side_effect = lambda xid, name, *_: self.props.get((xid, name))
        self.x.overridden.return_value = False
        self.x.pid.return_value = 42
        self.display = SimpleNamespace(read=Mock(), handle=None)
        with patch('dylathleen.session.windows.X11', return_value=self.x), \
                patch('dylathleen.session.windows.QTimer') as timer:
            timer.side_effect = Mock
            self.owner = Windows(self.display, Mock())
        self.owner.choices = {KEY: PROOF['digest']}
        self.owner.batch.isActive.return_value = False
        self.owner.retry.isActive.return_value = False
        self.addCleanup(self.owner.close)

    def event(self, xid, atom):
        self.display.handle(struct.pack('=B3xII20x', PROPERTY, xid, self.x.atoms[atom]))

    def inspect(self):
        return inspect(self.x, 3, [], self.owner.choices)

    def test_closed_requires_complete_observation_and_no_outstanding_record(self):
        self.owner.entries = [SimpleNamespace(key=KEY)]
        journal = SimpleNamespace(invalid=set(), rows={})
        self.owner.overrides = Mock(journal=journal)
        expected = [choice_token(KEY, PROOF['digest'])]
        self.props[1, CLIENTS] = ()
        self.owner.snapshot()
        self.assertEqual(expected, self.owner.report()['closed'])
        journal.rows[7] = SimpleNamespace(key=token(KEY))
        self.assertEqual([], self.owner.report()['closed'])
        journal.rows.clear()
        journal.invalid.add(7)
        self.assertEqual([], self.owner.report()['closed'])
        journal.invalid.clear()
        del self.props[1, CLIENTS]
        self.owner.snapshot()
        self.assertEqual([], self.owner.report()['closed'])
        self.props[1, CLIENTS] = (3,)
        self.x.subscribe.side_effect = Unavailable()
        self.owner.snapshot()
        self.assertEqual([], self.owner.report()['closed'])
        self.x.subscribe.side_effect = None
        self.owner.snapshot()
        self.assertTrue(self.owner.report()['pending'])
        del self.props[3, 'WM_CLASS']
        self.owner.flush()
        self.assertEqual([], self.owner.report()['closed'])
        self.owner.results[3] = 'dock', None
        self.assertEqual(expected, self.owner.report()['closed'])
        self.owner.entries.clear()
        self.assertEqual([], self.owner.report()['closed'])

    @patch('dylathleen.session.windows.identify', return_value=('eligible', PROOF))
    def test_optional_details_do_not_displace_or_reclassify_window_decisions(self, identify):
        self.owner.flush()
        failures = {3: Blocked('owner', '/tmp/data', 'UID 1, GID 2, 0755')}
        self.owner.overrides = Mock(status={3: 'blocked', 4: 'dynamic'}, failures=failures)
        report = self.owner.report()
        self.assertEqual('eligible', report['windows'][3]['reason'])
        self.assertEqual('/tmp/data', report['windows'][3]['icon_error']['path'])
        self.assertNotIn('icon_error', report['windows'][4])
        failures[3] = Blocked('owner', 'я' * 11000)
        report = self.owner.report()
        self.assertFalse(report['truncated'])
        self.assertLess(len(json.dumps(report)), 65536)
        self.assertEqual('blocked', report['windows'][3]['icon'])
        self.assertEqual('dynamic', report['windows'][4]['icon'])
        self.assertNotIn('icon_error', report['windows'][3])

    @patch('dylathleen.session.windows.identify', return_value=('eligible', PROOF))
    def test_subscribe_before_snapshot_flush_buffered_events_and_late_class(self, identify):
        self.assertEqual('subscribe', self.x.method_calls[0][0])
        self.assertEqual((1,), self.x.method_calls[0][1])
        del self.props[3, 'WM_CLASS']
        self.owner.flush()
        self.assertEqual(('class', None), self.owner.results[3])
        self.props[3, 'WM_CLASS'] = b'demo\0Demo\0'
        self.event(3, 'WM_CLASS')
        self.display.read.side_effect = lambda: self.event(3, '_NET_WM_ICON')
        self.owner.flush()
        self.assertNotIn(3, self.owner.results)
        self.display.read.side_effect = None
        self.owner.flush()
        self.assertTrue(self.owner.confirm(3, PROOF))
        self.assertFalse(self.owner.confirm(3, dict(PROOF, start=762)))
        identify.assert_called_with(42, [], self.owner.choices)

    @patch('dylathleen.session.windows.identify', return_value=('eligible', PROOF))
    def test_buffered_client_list_change_or_destroy_vetoes_prepared_write(self, identify):
        self.owner.flush()
        self.display.read.side_effect = lambda: self.event(1, CLIENTS)
        self.assertFalse(self.owner.before_write(3, PROOF))
        self.assertIn(3, self.owner.pending)
        self.display.read.side_effect = None
        self.owner.flush()
        self.assertTrue(self.owner.before_write(3, PROOF))
        self.display.read.side_effect = lambda: self.display.handle(struct.pack('=B3xII20x', DESTROY, 3, 3))
        self.assertFalse(self.owner.before_write(3, PROOF))
        self.assertNotIn(3, self.owner.clients)

    @patch('dylathleen.session.windows.identify', return_value=('eligible', PROOF))
    def test_declared_pid_does_not_authorize_lost_or_changed_xres_client(self, identify):
        self.props[3, '_NET_WM_PID'] = (9999,)
        self.x.pid.side_effect = [42, 43, Unavailable()]
        self.assertEqual(('changed', None), self.inspect())
        self.assertEqual(('xres', None), self.inspect())
        identify.assert_called_once_with(42, [], self.owner.choices)

    def test_skip_non_tasks_and_bad_window(self):
        for name, value in [(TYPE, (self.x.atoms[TYPE + '_DOCK'],)), (TYPE, (999,)),
                            (STATE, (self.x.atoms[STATE + '_SKIP_TASKBAR'],)), ('WM_TRANSIENT_FOR', (12,))]:
            self.props[3, name] = value
            self.assertIsNone(self.inspect()[1])
            del self.props[3, name]
        self.x.overridden.return_value = True
        self.assertEqual(('non-task', None), self.inspect())
        self.x.prop.side_effect = Unavailable()
        self.assertEqual(('unavailable', None), self.inspect())
        self.x.pid.assert_not_called()

    @patch('dylathleen.session.windows.identify', return_value=('eligible', PROOF))
    def test_destroy_xid_reuse_remap_lost_wm_and_replacement(self, identify):
        self.owner.flush()
        self.display.handle(struct.pack('=B3xII20x', DESTROY, 3, 3))
        self.assertFalse(self.owner.confirm(3, PROOF))
        self.assertNotIn(3, self.owner.results)
        identify.return_value = 'unmatched', None
        self.owner.flush()
        self.assertEqual(('unmatched', None), self.owner.results[3])
        self.display.handle(struct.pack('=B3xII20x', MAP, 3, 3))
        self.assertIn(3, self.owner.pending)
        del self.props[1, WM]
        self.event(1, WM)
        self.owner.flush()
        self.assertFalse(self.owner.results)
        self.props[1, WM] = self.props[5, WM] = (5,)
        self.props[1, CLIENTS] = (4,)
        self.event(1, WM)
        self.owner.flush()
        self.assertEqual({4}, self.owner.results.keys())
        self.assertEqual(5, self.owner.wm)

    @patch('dylathleen.session.windows.identify', return_value=('eligible', PROOF))
    def test_burst_coalesces_and_new_choice_drops_old_digest_without_inventory(self, identify):
        self.owner.flush()
        identify.reset_mock()
        for _ in range(100):
            self.event(4, 'WM_HINTS')
            self.event(4, '_NET_WM_ICON')
        self.owner.flush()
        identify.assert_called_once()
        self.owner.configure({KEY: 'b' * 64})
        self.assertFalse(self.owner.results)
        self.assertIsNone(self.owner.worker)
        self.assertEqual({3, 4}, self.owner.pending)

    def test_late_worker_and_duplicate_failure_cannot_restore_previous_inventory(self):
        first, second = Mock(), Mock()
        self.owner.worker = second
        self.owner.loaded(first, 1)
        self.assertIs(second, self.owner.worker)
        self.owner.loaded(second, 1)
        self.owner.loaded(second, 1)
        self.assertIsNone(self.owner.worker)
        self.owner.retry.start.assert_called_once_with(1000)
        self.owner.retries = 2
        self.owner.worker = first
        self.owner.loaded(first, 1)
        self.owner.retry.start.assert_called_once()

    @patch('dylathleen.session.windows.QProcess')
    def test_inventory_runs_once_per_change_and_coalesces_in_flight_changes(self, process_type):
        process = process_type.return_value
        self.owner.choices = {}
        self.owner.configure({KEY: 'one'})
        self.owner.configure({KEY: 'two'})
        self.owner.configure({KEY: 'three'}, force=True)
        self.owner.configure({KEY: 'four'}, force=True)
        process.start.assert_called_once()
        process.write.assert_called_once()
        self.owner.loaded(process, 0)
        self.assertEqual(2, process.start.call_count)
        self.owner.loaded(process, 1)
        self.assertIsNone(self.owner.worker)

    def test_inventory_changed_before_subscription_is_not_published(self):
        process = self.owner.worker = Mock()
        data = dict(entries=[dict(kind='bin', key='one', path='/app', device=7, number=12)],
                    paths={'/app': [7, 12, 33]}, errors=[])
        process.exitStatus.return_value = 0
        process.readAllStandardOutput.return_value = json.dumps(data).encode()
        with patch('dylathleen.session.windows.stamp', return_value=[7, 14, 53]):
            self.owner.loaded(process, 0)
        self.owner.watch.assert_called_once()
        self.assertEqual([], self.owner.entries)
        self.assertEqual(['changed'], self.owner.errors)
        self.owner.retry.start.assert_called_once()
