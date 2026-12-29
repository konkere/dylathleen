import io
import json
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from dylathleen.api.abstract.controller import InventoryState, SearchResult, UpdateCheckStatus
from dylathleen.api.abstract.model import PackageUpdate
from dylathleen.cli.controller import CLIManager
from dylathleen.session.updates import Check, list_updates, message, report, translations


class UpdateStatusTest(TestCase):
    def test_inventory_uses_cli_identities_and_ignores_only_excluded_updates(self):
        from dylathleen.gems.appimage.model import AppImage
        from dylathleen.gems.bin.model import BinApplication
        from dylathleen.gems.debget.model import DebGetApplication
        from dylathleen.gems.flatpak.model import FlatpakApplication
        from dylathleen.gems.snap.model import SnapApplication
        snap = SnapApplication(id='snap-id', name='tool', version='1', installed=True, rev='5')
        snap.update, snap.latest_version, snap.target_revision = True, '1', '6'
        image = AppImage(name='Editor', install_id='installation', installed=True)
        image.update, image.latest_version = True, '2'
        binary = BinApplication('/usr/bin/tool', {'version': '1'}, True, {'bin.scope.system': 'system'})
        binary.update, binary.latest_version = True, '3'
        deb = DebGetApplication('demo', None, ('1', 'installed'), 'github', '4', ())
        flatpaks = [FlatpakApplication(id='app', name='Editor', branch='stable', installation=scope,
                                      update=True, installed=True, latest_version='2', updates_ignored=scope == 'user')
                    for scope in ('system', 'user')]
        result = SearchResult([snap, image, binary, deb, *flatpaks], None, 6)
        self.assertEqual([PackageUpdate('snap-id', '1', 'Snap', 'tool', revision='6'),
                          PackageUpdate('installation', '2', 'AppImage', 'Editor'),
                          PackageUpdate('system:/usr/bin/tool', '3', 'bin', 'tool'),
                          PackageUpdate('demo', '4', 'debget', 'demo'),
                          PackageUpdate('app:stable:system', '2', 'Flatpak', 'Editor')], result.available_updates())

    def test_combined_check_distinguishes_unavailable_failed_and_review(self):
        from dylathleen.gems.appimage.model import AppImage
        from dylathleen.gems.snap.model import SnapApplication
        image = AppImage(name='Editor', installed=True)
        result = SearchResult([image], None, 1)
        result.inventory_states = {AppImage: InventoryState.CHECKED, SnapApplication: InventoryState.UNAVAILABLE}
        self.assertEqual(UpdateCheckStatus(), UpdateCheckStatus.from_inventory(result))
        for state in (InventoryState.FAILED, InventoryState.UNCHECKED, InventoryState.INCOMPLETE):
            result.inventory_states[SnapApplication] = state
            self.assertTrue(UpdateCheckStatus.from_inventory(result).incomplete)
        result.inventory_states[SnapApplication] = InventoryState.CHECKED
        image.source_problem = 'source_review'
        status = UpdateCheckStatus.from_inventory(result)
        self.assertTrue(status.incomplete and status.review_required)
        self.assertEqual('source_review', status.issues[0]['reason'])

    def test_russian_tray_count_uses_the_last_two_digits(self):
        i18n = translations('ru_RU')
        for form, counts in (('Доступно {} обновление', (1, 21, 101, 121)),
                             ('Доступны {} обновления', (2, 3, 4, 22, 24, 102, 124)),
                             ('Доступно {} обновлений', (5, 10, 11, 12, 13, 14, 20, 25, 100, 111, 114))):
            for count in counts:
                with self.subTest(count=count):
                    self.assertEqual(form.format(count), message({'counts': {'AppImage': count}}, i18n))
        state = {'counts': {'Snap': 10, 'Flatpak': 12}, 'incomplete': True, 'review': True}
        self.assertEqual(['Доступны 22 обновления', '  * Flatpak (12)', '  * Snap (10)',
                          i18n['tray.warning.incomplete'], i18n['tray.warning.appimage_review']],
                         message(state, i18n).splitlines())
        self.assertEqual('21 available updates', message({'counts': {'Snap': 21}}, translations('en')))
        self.assertEqual('2 available updates', message({'counts': {'Snap': 2}}, translations('en')))

    def test_cli_preserves_json_list_and_exposes_explicit_incomplete_status(self):
        manager = Mock()
        manager.list_updates.return_value = []
        manager.update_check_status.return_value = UpdateCheckStatus(incomplete=True, review_required=True)
        cli = CLIManager(manager)
        for with_status, expected in ((False, []), (True, {'updates': [], 'incomplete': True,
                                                         'review_required': True})):
            output = io.StringIO()
            with redirect_stdout(output):
                cli.list_updates('json', with_status)
            self.assertEqual(expected, json.loads(output.getvalue()))
        with redirect_stdout(io.StringIO()) as output:
            cli.list_updates('text')
        self.assertIn('AppImage source or build variant needs review', output.getvalue())

    def test_tray_only_reads_stdout_even_with_binary_stderr_and_spaces_in_path(self):
        record = PackageUpdate('demo', '2', 'Flatpak', 'Editor')
        with TemporaryDirectory() as root:
            cli = Path(root) / 'test cli'
            for incomplete in (False, True):
                payload = json.dumps(dict(updates=[record.as_dict()], incomplete=incomplete))
                cli.write_text(f"#!/bin/sh\nprintf 'warning\\377' >&2\necho '{payload}'\n")
                cli.chmod(0o700)
                with patch('dylathleen.session.updates.get_cli_path', return_value=str(cli)):
                    self.assertEqual(([record], incomplete, False), list_updates(Mock()))

    def test_tray_rejects_failed_cli_and_invalid_reports(self):
        valid = '{"updates": [], "incomplete": false}'
        invalid = ['', 'warning\n' + valid, '[]', '{}', '{"updates": {}, "incomplete": false}',
                   '{"updates": [], "incomplete": "false"}', '{"updates": [], "incomplete": false, "review_required": 1}',
                   '{"updates": [{"type": null, "id": "a", "name": "b", "version": "1"}], "incomplete": false}']
        with patch('dylathleen.session.updates.get_cli_path', return_value='/tmp/cli'), \
                patch('dylathleen.session.updates.execute') as run:
            for code, output in [(1, valid)] + [(0, value) for value in invalid]:
                with self.subTest(output=output):
                    run.return_value = Mock(returncode=code, stdout=output)
                    self.assertIsNone(list_updates(Mock()))

    def test_worker_distinguishes_failure_from_partial_report(self):
        with TemporaryDirectory() as tmp, patch('dylathleen.session.updates.current_minutes', return_value=60), \
                patch('dylathleen.session.updates.TRAY_CHECK_FILE', tmp + '/marker'), \
                patch('dylathleen.session.updates.list_updates', side_effect=[None, OSError(), ([], True, False)]):
            for generation, alert in enumerate([True, False, True]):
                worker = Check(Path(tmp), generation)
                worker.run()
                self.assertEqual(alert, worker.alert)
                self.assertEqual(generation < 2, worker.state.get('failed', False))
            self.assertTrue(worker.state['incomplete'])

    def test_tray_failure_preserves_icon_and_deduplicates_until_valid_result(self):
        state = {'keys': ['Snap:demo:2']}
        i18n = translations('en')
        state, alert = report(state, None)
        self.assertTrue(alert)
        self.assertIn(i18n['tray.warning.failed'], message(state, i18n))
        self.assertFalse(report(state, None)[1])
        state, alert = report(state, ([], True, False))
        self.assertTrue(alert)
        self.assertIn(i18n['tray.warning.incomplete'], message(state, i18n))
        self.assertEqual(['Snap:demo:2'], state['keys'])
        state, _ = report(state, ([], False, False))
        self.assertFalse(state['keys'])
        self.assertTrue(report(state, None)[1])

    def test_tray_snapshot_requires_a_recent_successful_service_report(self):
        from dylathleen.cli.controller import system_snapshot
        data = {'debget': {'demo': ['1', 'installed', 'apt']}, 'checked': 100}
        with (patch('dylathleen.cli.controller.load', return_value=data),
              patch('dylathleen.cli.controller.time.time', return_value=200),
              patch('dylathleen.cli.controller.version_cache_seconds', return_value=300)):
            self.assertEqual({'bin'}, set(system_snapshot()['errors']))
            data['checked'] = -200
            self.assertEqual(['debget:demo'], system_snapshot()['stale'])
            data.update(bins={'/bin/tool': {'pinned': True}}, unsupported=['debget:demo'])
            self.assertEqual([], system_snapshot()['stale'])
            self.assertEqual({}, system_snapshot()['errors'])
            self.assertNotIn('errors', data)

    def test_cli_and_tray_keep_other_updates_on_backend_failure(self):
        from dylathleen.view.core.controller import GenericSoftwareManager
        from dylathleen.view.core.config import CoreConfigManager
        from dylathleen.gems.snap.model import SnapApplication
        from dylathleen.gems.flatpak.model import FlatpakApplication
        failed, working = Mock(), Mock()
        for backend, model in ((failed, SnapApplication), (working, FlatpakApplication)):
            backend.get_managed_types.return_value = {model}
            backend.can_work.return_value = (True, None)
        failed.list_updates.side_effect = OSError('unavailable')
        working.list_updates.return_value = [PackageUpdate('example', '2', 'Flatpak', 'Editor')]
        working.update_check_status.return_value = UpdateCheckStatus()
        manager = GenericSoftwareManager([failed, working], Mock(), CoreConfigManager().get_default_config())
        with redirect_stdout(io.StringIO()) as output:
            CLIManager(manager).list_updates('json', True)
        with (patch('dylathleen.session.updates.get_cli_path', return_value='/tmp/dylathleen-cli'),
              patch('dylathleen.session.updates.execute', return_value=Mock(returncode=0, stdout=output.getvalue()))):
            updates, incomplete, review = list_updates(Mock())
        self.assertTrue(incomplete)
        self.assertFalse(review)
        self.assertEqual(['Editor'], [u.name for u in updates])
        state, _ = report({}, (updates, incomplete, review))
        self.assertEqual('1 update\nIncomplete', message(state, {
            'tray.action.manage': 'Manage', 'notification.update': '{} update', 'tray.warning.incomplete': 'Incomplete'}))

    def test_tray_receives_incomplete_check_without_mistaking_it_for_no_updates(self):
        with patch('dylathleen.session.updates.get_cli_path', return_value='/path with spaces/dylathleen-cli'), \
                patch('dylathleen.session.updates.execute',
                      return_value=Mock(returncode=0, stdout='{"updates": [], "incomplete": true, "review_required": true}')) as execute:
            self.assertEqual(([], True, True), list_updates(Mock()))
        execute.assert_called_once_with(['/path with spaces/dylathleen-cli', 'updates', '-f', 'json',
                                         '--with-status', '--system-snapshot'], None, None)

    def test_tray_recognizes_new_snap_revision_with_same_version(self):
        previous = {'keys': ['Snap:runtime:1:gnome:180']}
        result = {'updates': [PackageUpdate('runtime', '1', 'Snap', 'gnome', revision='184').as_dict()],
                  'incomplete': False, 'review_required': False}
        with patch('dylathleen.session.updates.get_cli_path', return_value='/usr/bin/dylathleen-cli'), \
                patch('dylathleen.session.updates.execute', return_value=Mock(returncode=0, stdout=json.dumps(result))):
            state = list_updates(Mock())
        updated, alert = report(previous, state)
        self.assertTrue(alert)
        self.assertEqual(['Snap:runtime:1:gnome:184'], updated['keys'])
        self.assertFalse(report(updated, state)[1])

    def test_tray_notifies_once_when_incomplete_check_becomes_actionable(self):
        state = dict(keys=['AppImage:demo:2'], incomplete=True)
        result = ([], True, True)
        updated, alert = report(state, result)
        self.assertTrue(alert)
        self.assertFalse(report(updated, result)[1])
        self.assertEqual(state['keys'], updated['keys'])
        i18n = translations('en')
        self.assertIn(i18n['tray.warning.appimage_review'], message(updated, i18n))

    def test_gui_warnings_do_not_request_releases(self):
        from dylathleen.view.core.controller import GenericSoftwareManager

        manager = Mock(managers=[])
        manager.context.is_internet_available.return_value = True
        self.assertEqual([], GenericSoftwareManager.list_warnings(manager))
        manager.http_client.get_json.assert_not_called()
        manager.context.http_client.get_json.assert_not_called()

    def test_registered_debget_update_for_dylathleen_is_an_ordinary_package(self):
        update = PackageUpdate('dylathleen', '1.1.1', 'debget', 'Dylath-Leen')
        state, alert = report({}, ([update], False, False))
        self.assertTrue(alert)
        self.assertEqual('1 available update', message(state, translations('en')))
        self.assertEqual(['debget:dylathleen:1.1.1'], state['keys'])
