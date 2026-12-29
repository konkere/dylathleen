"""Run the real bin against a local GitHub-compatible release API when installed."""
import io
import json
import logging
import os
import shutil
import subprocess
import tarfile
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import unquote, urlsplit

import requests

from dylathleen.api.abstract.handler import ProcessWatcher
from dylathleen.api.progress import Phase
from dylathleen.api.abstract.view import SingleSelectComponent, TextInputComponent
from dylathleen.commons.app_launch import LaunchProfile, LaunchProfiles
from dylathleen.daemon.client import UpgradeCancelled
from dylathleen.gems.bin import client
from dylathleen.gems.bin import registry, releases
from dylathleen.gems.bin.client import BinCommand, BinError, ChoiceRequired
from dylathleen.gems.bin.controller import BinManager
from dylathleen.view.util.translation import get_locale_keys


def executable_archive(version, replacement=False, icons=False):
    content = io.BytesIO()
    with tarfile.open(fileobj=content, mode='w:gz') as archive:
        for filename in ('other', 'replacement' if replacement else 'tool'):
            body = f"#!/bin/sh\nprintf '%s\\n' '{filename} {version}'\n".encode()
            entry = tarfile.TarInfo(f'tool-{version}/{filename}')
            entry.mode = 0o755
            entry.size = len(body)
            archive.addfile(entry, io.BytesIO(body))
            if icons:
                resources = {
                    f'{filename}.desktop': f'[Desktop Entry]\nType=Application\nExec={filename} %F\nIcon={filename}\n',
                    f'icons/scalable/apps/{filename}.svg': f'<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32">'
                                                           f'<title>{filename} {version}</title><circle r="10"/></svg>'
                }
                for name, text in resources.items():
                    resource = tarfile.TarInfo(f'tool-{version}/{name}')
                    resource.mode = 0o644
                    resource.size = len(text)
                    archive.addfile(resource, io.BytesIO(text.encode()))
    return content.getvalue()


class ReleaseHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        endpoint = unquote(urlsplit(self.path).path)
        if endpoint.startswith('/asset/'):
            version, asset = endpoint.split('/')[-2:]
            if asset.endswith('.tar.gz'):
                body = executable_archive(version, replacement=version == 'v3.0.0', icons=self.server.icons)
            else:
                body = b'other asset'
            self.send_response(200)
            if self.server.asset_length_known:
                self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            try:
                for start in range(0, len(body), 16):
                    if start:
                        time.sleep(self.server.asset_interval)
                    self.wfile.write(body[start:start + 16])
                    self.wfile.flush()
                    self.server.asset_started.set()
            except (BrokenPipeError, ConnectionResetError):
                pass
            return

        def release(version, prerelease=False):
            base = f'tool-{version}-linux' if version != 'v3.0.0' else 'replacement-linux'
            assets = []
            for name in (f'{base}.tar.gz', 'different-platform.zip', 'SHA256SUMS.txt', 'tool-source.zip'):
                assets.append({'name': name, 'url': f'{self.server.base}/asset/{version}/{name}',
                               'browser_download_url': f'https://github.com/example/tool/asset/{version}/{name}'})
            return {'tag_name': version, 'html_url': f'https://github.com/example/tool/releases/tag/{version}',
                    'assets': assets, 'prerelease': prerelease, 'draft': False}

        if self.server.fail_checks and endpoint.endswith('/latest'):
            self.send_error(503)
            return
        if endpoint.endswith('/releases'):
            data = [release('v4.0.0-rc1', True), release(self.server.latest), release('v1.0.0')]
        else:
            data = release(self.server.latest if endpoint.endswith('/latest') else endpoint.rsplit('/', 1)[-1])
        body = json.dumps(data).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class ReleaseSession:
    def __init__(self, base):
        self.base = base

    def get(self, url, **kwargs):
        path = urlsplit(url).path
        if path.startswith('/repos/'):
            path = '/api/v3' + path
        else:
            path = path.removeprefix('/example/tool')
        return requests.get(self.base + path, **kwargs)


class Watcher(ProcessWatcher):
    def __init__(self):
        self.fields = []
        self.errors = []
        self.progress = []
        self.lines = []

    def print(self, text):
        self.lines.append(text)

    def report_progress(self, progress):
        self.progress.append(progress)

    def request_confirmation(self, title, body, components, **kwargs):
        for field in components[0].components:
            self.fields.append(field)
            if isinstance(field, TextInputComponent) and field.label == 'Repository URL':
                field.set_value('https://github.com/example/tool')
            elif isinstance(field, SingleSelectComponent):
                selections = {
                    'Release': lambda value: value.version == 'v1.0.0',
                    'Release file': lambda value: value.name.endswith('.tar.gz'),
                    'File inside archive': lambda value: value.endswith(('/tool', '/replacement')),
                }
                if field.label in selections:
                    select = selections[field.label]
                    field.value = next(option for option in field.options if option.value and select(option.value))
        return True

    def show_message(self, title, body, type_):
        self.errors.append(body)


class ExitCodeTest(unittest.TestCase):
    def test_update_errors_are_not_no_update(self):
        with BinCommand('bin') as command:
            with patch.object(command, 'run', return_value=(1, 'HTTP 503')):
                with self.assertRaisesRegex(BinError, 'HTTP 503'):
                    command.check()
            with patch.object(command, 'run', return_value=(3, 'unrecognized update output')):
                with self.assertRaisesRegex(BinError, 'unrecognized'):
                    command.check()

    def test_prompt_on_eof_is_rejected_even_if_bin_returns_success(self):
        with BinCommand('bin') as command:
            with patch.object(command, 'run', return_value=(0, 'Select an option [1]: ')):
                with self.assertRaises(ChoiceRequired):
                    command.update()


@unittest.skipUnless(shutil.which('bin'), 'marcosnils/bin is not installed')
class BinIntegrationTest(unittest.TestCase):
    def setUp(self, live_backend=False):
        result = subprocess.run(['bin', '--version'], capture_output=True, text=True)
        if not result.stdout.startswith('bin version '):
            self.skipTest('marcosnils/bin is not installed')
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        server = ThreadingHTTPServer(('127.0.0.1', 0), ReleaseHandler)
        server.base = f'http://127.0.0.1:{server.server_port}'
        server.latest = 'v2.0.0'
        server.fail_checks = False
        server.icons = False
        server.asset_interval = 0
        server.asset_length_known = True
        server.asset_started = Event()
        self.server = server
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)

        self.config = self.root / 'config.json'
        self.enterContext(patch.dict(os.environ, {'HOME': str(self.root), 'BIN_CONFIG': str(self.config),
                                                 'GHES_BASE_URL': server.base + '/', 'GHES_UPLOAD_URL': server.base + '/',
                                                 'GHES_AUTH_TOKEN': 'test-fixture'}))
        self.enterContext(patch('dylathleen.gems.bin.controller.is_root', return_value=False))
        self.enterContext(patch('dylathleen.gems.bin.controller.Repository', side_effect=self.repository))
        locale = Path(releases.__file__).with_name('resources') / 'locale'
        self.manager = BinManager(SimpleNamespace(i18n={**get_locale_keys('en', str(locale))[1],
                                                        'proceed': 'Proceed', 'cancel': 'Cancel', 'error': 'Error'},
                                                  logger=logging.getLogger(__name__)))
        self.manager.settings_path = self.root / 'settings.json'
        self.manager.launcher.profiles = LaunchProfiles(self.root / 'launch.json')
        self.manager.check_cache = self.root / 'bin-updates.json'
        self.manager.descriptions.directory = self.root / 'descriptions'
        self.enterContext(patch.object(self.manager.descriptions, '_fetch', return_value=''))
        self.addCleanup(self.manager.descriptions.pool.shutdown)
        if not live_backend:
            self.enterContext(patch('dylathleen.gems.bin.controller.backend.refresh', return_value=({}, '')))
        self.watcher = Watcher()
        self.binary = self.root / '.local/bin/tool'

    def enterContext(self, context):
        value = context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)
        return value

    def repository(self, url, **kwargs):
        return releases.Repository(url, session=ReleaseSession(self.server.base), **kwargs)

    def test_native_download_reports_measured_intermediate_progress(self):
        self.server.asset_interval = .12
        release = self.repository('https://github.com/example/tool').release('v1.0.0')
        with BinCommand('bin', watcher=self.watcher) as command:
            entry = command.install(release.url, release.assets[0].name, 'tool-v1.0.0/tool')
        self.assertEqual('v1.0.0', entry['version'])
        self.assertTrue(any(progress.phase is Phase.DOWNLOADING and progress.fraction is not None
                            and 0 < progress.fraction < 1 for progress in self.watcher.progress), self.watcher.progress)

    def test_native_download_without_length_reports_only_received_bytes(self):
        self.server.asset_interval = .12
        self.server.asset_length_known = False
        release = self.repository('https://github.com/example/tool').release('v1.0.0')
        with BinCommand('bin', watcher=self.watcher) as command:
            command.install(release.url, release.assets[0].name, 'tool-v1.0.0/tool')
        transfers = [p for p in self.watcher.progress if p.bytes_done]
        self.assertTrue(transfers)
        self.assertTrue(all(p.fraction is None and p.bytes_total is None for p in transfers))
        self.assertFalse(any('?%' in line for line in self.watcher.lines))

    def installed(self):
        return self.manager.read_installed(None, -1, True, None, True).installed[0]

    def run_binary(self):
        return subprocess.check_output([self.binary], text=True).strip()

    def upgrade(self, package):
        requirements = self.manager.get_upgrade_requirements([package], None, self.watcher)
        self.assertTrue(self.manager.upgrade(requirements, None, self.watcher), self.watcher.errors)

    def test_slow_download_can_install_and_update_with_native_bin(self):
        self.server.asset_interval = .05
        with patch.object(client, 'TRANSFER_IDLE_TIMEOUT', .4), patch.object(client, 'POLL_INTERVAL', .03):
            started = time.monotonic()
            self.assertTrue(self.manager.install_url(None, self.watcher), self.watcher.errors)
            self.assertGreater(time.monotonic() - started, client.TRANSFER_IDLE_TIMEOUT)
            package = self.installed()
            started = time.monotonic()
            self.upgrade(package)
            self.assertGreater(time.monotonic() - started, client.TRANSFER_IDLE_TIMEOUT)
        self.assertEqual(self.run_binary(), 'tool v2.0.0')

    def test_stalled_or_cancelled_download_preserves_binary_and_pending_update(self):
        self.assertTrue(self.manager.install_url(None, self.watcher), self.watcher.errors)
        original = self.installed()
        requirements = self.manager.get_upgrade_requirements([original], None, self.watcher)
        self.server.asset_interval = 2
        with patch.object(client, 'TRANSFER_IDLE_TIMEOUT', .4), patch.object(client, 'POLL_INTERVAL', .02):
            self.assertFalse(self.manager.upgrade(requirements, None, self.watcher))
            self.assertTrue(any('made no progress' in message for message in self.watcher.errors))
            self.server.asset_started.clear()
            with patch.object(self.watcher, 'should_stop', self.server.asset_started.is_set):
                with self.assertRaises(UpgradeCancelled):
                    self.manager.upgrade(requirements, None, self.watcher)
        with patch.object(BinCommand, 'check', side_effect=AssertionError('unexpected network refresh')):
            current, = self.manager.read_installed_after_transaction(None, True).installed
        self.assertEqual((current.version, current.latest_version, current.update), ('v1.0.0', 'v2.0.0', True))
        self.assertEqual(self.run_binary(), 'tool v1.0.0')

    def test_install_tag_detect_update_preserve_asset_and_archive_path(self):
        self.assertTrue(self.manager.install_url(None, self.watcher), self.watcher.errors)
        self.assertEqual(self.run_binary(), 'tool v1.0.0')
        tag = next(field for field in self.watcher.fields if field.label == 'Release')
        self.assertEqual(tag.init_value.value.version, 'v2.0.0')
        asset = next(field for field in self.watcher.fields if field.label == 'Release file')
        self.assertEqual([option.label for option in asset.options[1:]],
                         ['tool-v1.0.0-linux.tar.gz', 'different-platform.zip'])
        self.assertTrue(any(field.label == 'File inside archive' for field in self.watcher.fields))

        package = self.installed()
        self.assertFalse(package.pinned)
        self.assertEqual(package.version, 'v1.0.0')
        self.assertTrue(package.update)
        self.assertEqual(package.latest_version, 'v2.0.0')
        self.assertTrue(self.manager.pin(package, None, self.watcher))
        pinned = self.installed()
        self.assertTrue(pinned.pinned)
        self.assertFalse(pinned.update)
        self.assertTrue(self.manager.unpin(pinned, None, self.watcher))

        self.watcher.fields.clear()
        self.upgrade(self.installed())
        self.assertEqual(self.watcher.fields, [])
        self.assertEqual(self.run_binary(), 'tool v2.0.0')
        current = registry.read_registry(self.config)['bins'][str(self.binary)]
        self.assertEqual(current['version'], 'v2.0.0')
        self.assertEqual(current['url'], 'https://github.com/example/tool/releases/tag/v2.0.0')
        self.assertEqual(current['selected_asset'], 'tool-v2.0.0-linux.tar.gz')
        self.assertEqual(current['package_path'], 'tool-v2.0.0/tool')
        self.assertFalse(current['pinned'])
        self.assertFalse(self.installed().update)

        self.server.latest = 'v3.0.0'
        self.upgrade(self.installed())
        self.assertTrue(any(field.label == 'Release file' for field in self.watcher.fields))
        self.assertEqual(self.run_binary(), 'replacement v3.0.0')
        package = self.installed()
        self.assertEqual(package.entry['package_path'], 'tool-v3.0.0/replacement')
        self.assertTrue(self.manager.uninstall(package, None, self.watcher, None).success)
        self.assertFalse(self.binary.exists())
        self.assertEqual(registry.read_registry(self.config)['bins'], {})

    def test_archive_resources_follow_selected_member_on_install_and_reselection(self):
        self.server.icons = True
        with patch('dylathleen.gems.bin.icons.CACHE_DIR', str(self.root / 'cache')):
            self.assertTrue(self.manager.install_url(None, self.watcher), self.watcher.errors)
            first = self.installed().get_icon_repository().path
            self.assertIn('tool v1.0.0', first.read_text())
            self.upgrade(self.installed())
            # Direct CLI updates expose only the binary, never reuse the old image.
            self.assertFalse(self.installed().get_icon_repository().path.exists())
            self.server.latest = 'v3.0.0'
            self.upgrade(self.installed())
            last = self.installed().get_icon_repository().path
            self.assertIn('replacement v3.0.0', last.read_text())
            self.assertNotEqual(first, last)
            self.assertEqual(self.run_binary(), 'replacement v3.0.0')

    def test_api_failure_is_reported_with_installed_entry(self):
        self.assertTrue(self.manager.install_url(None, self.watcher), self.watcher.errors)
        self.server.fail_checks = True
        package = self.installed()
        self.assertFalse(package.update)
        self.assertIn('503', package.update_error)
        self.assertTrue(any('503' in message for message in self.manager.list_warnings(True)))
        self.assertEqual(self.run_binary(), 'tool v1.0.0')

    def test_change_user_directory_rejects_conflict_and_updates_registry_on_retry(self):
        self.assertTrue(self.manager.install_url(None, self.watcher), self.watcher.errors)
        installed = self.installed()
        self.manager.launcher.profiles.save(self.manager.launcher.key(installed),
                                            LaunchProfile('gui', str(self.binary), ('--example',)))
        self.assertEqual(self.installed().launch_state.command.argv, (str(self.binary), '--example'))
        settings = next(self.manager.get_settings())
        directory, _ = settings.component.components[0].components
        directory.set_value('~/commands')
        new_path = self.root / 'commands/tool'
        new_path.parent.mkdir()
        new_path.write_text('unrelated')
        self.assertFalse(settings.save()[0])
        self.assertEqual(self.manager._directories()['user'], '~/.local/bin')
        self.assertEqual(self.run_binary(), 'tool v1.0.0')
        self.assertEqual(self.installed().launch_state.command.argv, (str(self.binary), '--example'))
        self.assertEqual(new_path.read_text(), 'unrelated')
        new_path.unlink()
        self.assertEqual(settings.save(), (True, None))
        self.assertFalse(self.binary.exists())
        self.assertEqual(subprocess.check_output([new_path], text=True).strip(), 'tool v1.0.0')
        self.assertEqual(list(registry.read_registry(self.config)['bins']), [str(new_path)])
        moved = self.installed()
        self.assertEqual(moved.launch_profile.path, str(new_path))
        self.assertEqual(moved.launch_state.command.argv, (str(new_path), '--example'))
        self.upgrade(moved)
        self.assertEqual(self.installed().launch_state.command.argv, (str(new_path), '--example'))
