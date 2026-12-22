import io
import json
import zipfile
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import patch

from requests import Response

from dylathleen.gems.bin.archive_icons import ArchiveIcons
from dylathleen.gems.bin.releases import archive_members
from dylathleen.gems.bin.icons import ReleaseIcon, icon_path

DESKTOP = b'[Desktop Entry]\nType=Application\nExec=tool %F\nIcon=tool\n'
LOGO = 'icons/hicolor/256x256/apps/tool.png'


def response(data, status=200, **headers):
    result = Response()
    result.status_code = status
    result.headers.update(headers)
    result._content = data if isinstance(data, bytes) else json.dumps(data).encode()
    result._content_consumed = True
    return result


def blob(path, mode='100644'):
    return {'path': path, 'type': 'blob', 'mode': mode}


class ReleaseIconTest(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        cache = patch('dylathleen.gems.bin.icons.CACHE_DIR', folder.name)
        cache.start()
        self.addCleanup(cache.stop)
        self.entry = dict(url='https://github.com/user/repo/releases/tag/v1', version='v1', hash='abc',
                          package_path='tool-v1/tool', selected_asset='tool-linux.tar.gz')
        self.source = ReleaseIcon.for_entry('user', '/bin/custom', self.entry)
        self.cancelled = Event()

    def test_exact_repository_and_release_cache_identity(self):
        for change in ({'url': 'https://other.invalid/user/repo'}, {'url': 'https://user:token@github.com/u/p'},
                       {'url': 'https://gitlab.com/user/..'}, {'version': '../HEAD'}, {'version': None}, {'version': 'v3'}):
            self.assertIsNone(ReleaseIcon.for_entry('user', '/bin/tool', {**self.entry, **change}))
        for change in ({'hash': 'def'}, {'version': 'v2', 'url': 'https://github.com/user/repo/releases/tag/v2'}, {'package_path': 'another'},
                       {'url': 'https://gitlab.com/user/repo'}, {'selected_asset': 'other.zip'}):
            other = ReleaseIcon.for_entry('user', '/bin/custom', {**self.entry, **change})
            self.assertNotEqual(other.path, self.source.path)
        self.assertNotEqual(ReleaseIcon.for_entry('system', '/bin/custom', self.entry).path, self.source.path)
        self.source.path.parent.mkdir(parents=True)
        other = self.root / 'foreign'
        self.source.path.symlink_to(other)
        with self.assertRaises(FileExistsError):
            self.source.store(b'example')
        self.assertFalse(other.exists())

    def test_forges_use_only_exact_tag_without_credentials_or_redirects(self):
        for host in ('github.com', 'gitlab.com', 'codeberg.org'):
            with self.subTest(host=host), patch('requests.Session.get') as get, \
                    patch('dylathleen.gems.bin.releases.github_token') as token:
                source = ReleaseIcon.for_entry('user', '/bin/custom', {**self.entry, 'url': f'https://{host}/user/repo'})
                tree = [blob('resources/tool.desktop'), blob(LOGO), blob('icons/hicolor/16x16/apps/tool.png')]
                if host == 'github.com':
                    pages = [response(dict(tree=tree, truncated=False))]
                elif host == 'gitlab.com':
                    pages = [response(tree[:1], **{'X-Next-Page': '2'}), response(tree[1:])]
                else:
                    pages = [response(dict(tree=tree[:1], truncated=True)), response(dict(tree=tree[1:], truncated=False))]
                get.side_effect = [*pages, response(DESKTOP), response(b'png')]
                self.assertEqual(b'png', source.download(4096, self.cancelled))
                self.assertEqual(len(pages) + 2, get.call_count)
                for call in get.call_args_list:
                    self.assertFalse(call.kwargs['allow_redirects'])
                    self.assertTrue(call.kwargs['stream'])
                    self.assertIn('v1', str(call))
                token.assert_not_called()
                self.assertIn('256x256', get.call_args.args[0])

    def test_manual_logos_do_not_change_automatic_cache_or_cross_the_release(self):
        tree = [blob(path) for path in ('logo.png', 'site/tool-logo.svg', 'shot.png', '../logo.png',
                                        'tool.desktop', 'assets/logo.exe', 'other/tool.png', 'plugin/icon.png')]
        responses = [response(dict(tree=tree, truncated=False)), response(DESKTOP),
                     response(b'first'), response(b'second'), response(b'third')]
        with patch('requests.Session.get', side_effect=responses) as get:
            results = list(self.source.alternatives(4096, self.cancelled))
        self.assertEqual(['github.com/user/repo@v1/' + path for path in
                          ('other/tool.png', 'logo.png', 'site/tool-logo.svg')], [path for path, _ in results])
        self.assertTrue(all('v1' in str(call) and not call.kwargs['allow_redirects'] for call in get.call_args_list))
        self.assertFalse(self.source.path.exists())
        self.assertFalse(self.source.path.with_suffix('.missing').exists())

    def test_manual_readme_fallback_rejects_foreign_images_and_parent_paths(self):
        body = (b'![Logo](./logo.png) <source srcset=".github/assets/logo-dark.svg"> ![other](../logo.svg) '
                b'<img src=".github/assets/../../../logo.svg"> <img src=".git/logo.svg"> '
                b'<img src="https://example.invalid/logo.png"> ![other](//server/icon.svg)')
        with patch('requests.Session.get', side_effect=[response(dict(tree=[], truncated=True)),
                                                       response(body), response(b'one'), response(b'two')]) as get:
            results = list(self.source.alternatives(4096, self.cancelled))
        self.assertEqual([b'one', b'two'], [content for _, content in results])
        self.assertEqual(4, get.call_count)
        self.assertTrue(all(call.args[0].startswith('https://raw.githubusercontent.com/user/repo/refs/tags/v1/')
                            for call in get.call_args_list[1:]))

    def test_logo_alone_competing_icons_and_unsafe_desktops_are_ineligible(self):
        files = {'tool.desktop': DESKTOP, LOGO: b'image', 'assets/logo.svg': b'logo', 'README.md': b'logo'}
        for paths in (['assets/logo.svg', 'README.md'], [*files, 'extra/tool.desktop'],
                      [*files, 'assets/tool.svg'], ['tool.desktop', 'assets/logo.svg']):
            self.assertIsNone(icon_path(paths, 'tool', lambda path, limit: files[path]))
        for data in (b'invalid', DESKTOP.replace(b'tool %F', b'other tool'), DESKTOP + b'Hidden=true\n',
                     DESKTOP.replace(b'Icon=tool', b'Icon=../tool')):
            self.assertIsNone(icon_path(files, 'tool', lambda path, limit: data))

    def test_explicit_packaging_rename_only(self):
        files = {'tool.desktop': DESKTOP, 'assets/tool-logo-mark.svg': b'icon', 'assets/tool-logo-drop.svg': b'logo',
                 'tools/cross-compile.sh': b'cp tool.desktop tool-$VERSION\ncp assets/tool-logo-mark.svg tool-$VERSION/tool.svg\n'}
        def resolve():
            return icon_path(files, 'tool', lambda path, limit: files[path], repository=True)
        self.assertEqual('assets/tool-logo-mark.svg', resolve())
        files['tools/cross-compile.sh'] = b'cp assets/tool-logo-mark.svg tool-$VERSION/tool.svg\n'
        self.assertIsNone(resolve())

    def test_shared_negative_cache_cancellation_and_retry(self):
        with patch('requests.Session.get') as get:
            get.return_value = response(dict(tree=[blob('tool.desktop', '120000'), blob(LOGO)], truncated=False))
            self.assertIsNone(self.source.download(4096, self.cancelled))
            self.assertIsNone(self.source.download(4096, self.cancelled))
            get.assert_called_once()
            os.utime(self.source.path.with_suffix('.missing'), (1, 1))
            get.return_value = response(dict(tree=[blob('tool.desktop'), blob(LOGO)], truncated=True))
            self.assertIsNone(self.source.download(4096, self.cancelled))
            self.assertIsNone(self.source.download(4096, self.cancelled))
            self.assertEqual(2, get.call_count)
            os.utime(self.source.path.with_suffix('.error'), (1, 1))
            self.cancelled.set()
            self.assertIsNone(self.source.download(4096, self.cancelled))
            self.assertEqual(2, get.call_count)

    def test_oversized_tree_is_not_used(self):
        with patch('requests.Session.get', return_value=response(b'x' * 33)) as get:
            self.assertIsNone(self.source.download(32, self.cancelled))
            get.assert_called_once()
            self.assertFalse(self.source.path.exists())

    def test_zip_skips_links_bad_paths_and_invalid_images(self):
        data = io.BytesIO()
        with zipfile.ZipFile(data, 'w') as archive:
            binary = zipfile.ZipInfo('tool-v1/tool')
            binary.external_attr = 0o100755 << 16
            archive.writestr(binary, b'binary')
            archive.writestr('tool-v1/tool.desktop', DESKTOP)
            archive.writestr('tool-v1/tool.png', b'not an image')
            archive.writestr('../tool.desktop', DESKTOP)
            link = zipfile.ZipInfo('tool-v1/tool.svg')
            link.external_attr = 0o120777 << 16
            archive.writestr(link, b'/etc/passwd')
        icons = ArchiveIcons()
        self.assertEqual(['tool-v1/tool'], archive_members(data, icons=icons))
        self.assertEqual({'tool-v1/tool.desktop', 'tool-v1/tool.png'}, set(icons.files))
        icons.store('user', '/bin/custom', self.entry)
        self.assertFalse(self.source.path.exists())

    def test_archive_rejects_duplicate_resources_and_bounds_expansion(self):
        for size in (2, 17 * 1024 * 1024):
            icons = ArchiveIcons()
            icons.capture('tool.svg', 2, lambda: io.BytesIO(b'ok'))
            icons.capture('tool.svg' if size == 2 else 'other.svg', size, lambda: self.fail('unexpected read'))
            self.assertEqual(0, icons.remaining)
