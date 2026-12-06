import json
from logging import getLogger
from unittest import TestCase
from unittest.mock import patch

from requests import ReadTimeout, Response

from dylathleen.gems.snap.snapd import ChangeNotFound, LOCAL_TIMEOUT, STORE_TIMEOUT, SnapdClient


class SnapdClientTest(TestCase):
    def test_missing_snap_is_an_empty_store_result(self):
        client = SnapdClient(getLogger(__name__))
        response = Response()
        response.status_code = 404
        response._content = json.dumps({'result': {'kind': 'snap-not-found'}}).encode()
        response._content_consumed = True
        with patch.object(client.session, 'get', return_value=response) as get:
            self.assertEqual(client.find_by_name('local-snap'), [])
        self.assertEqual(get.call_args.kwargs['timeout'], STORE_TIMEOUT)

    def test_store_timeout_is_distinct_from_empty_result(self):
        client = SnapdClient(getLogger(__name__))
        with patch.object(client.session, 'get', side_effect=ReadTimeout), self.assertLogs(level='WARNING'):
            self.assertIsNone(client.find_by_name('chromium'))
            self.assertIsNone(client.available_updates())

    def test_local_change_request_has_its_own_timeout(self):
        client = SnapdClient(getLogger(__name__))
        response = Response()
        response.status_code = 200
        response._content = b'{"status-code": 200, "result": {"ready": true, "status": "Done"}}'
        response._content_consumed = True
        with patch.object(client.session, 'get', return_value=response) as get:
            self.assertEqual(client.change('42'), {'ready': True, 'status': 'Done'})
        self.assertEqual(get.call_args.kwargs['timeout'], LOCAL_TIMEOUT)

    def test_change_disappearance_is_distinct_from_a_network_timeout(self):
        client = SnapdClient(getLogger(__name__))
        response = Response()
        response.status_code = 404
        response._content = b'{"status-code": 404, "result": {"message": "cannot find change with id 42"}}'
        response._content_consumed = True
        with patch.object(client.session, 'get', side_effect=[ReadTimeout, response]), self.assertLogs(level='WARNING'):
            self.assertIsNone(client.change('42'))
            with self.assertRaises(ChangeNotFound):
                client.change('42')

    def test_active_changes_are_filtered_by_snap_name(self):
        client = SnapdClient(getLogger(__name__))
        with patch.object(client, '_get', return_value=[]) as get:
            self.assertEqual(client.active_changes('chromium'), [])
        get.assert_called_once_with('changes', list, {'select': 'in-progress', 'for': 'chromium'})
