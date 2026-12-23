import json
import os
import shutil
import socket
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from dylathleen.session.identity import Installation, identify, inode, client, same_session, start
from dylathleen.session.inventory import bins, collect, images, key, snaps, split


class IdentityTest(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        env = patch.dict(os.environ, DISPLAY=':80', XDG_SESSION_ID='lab', HOME=tmp.name)
        env.start()
        self.addCleanup(env.stop)
        self.proc = self.root / 'proc/76'
        self.proc.mkdir(parents=True)
        (self.proc / 'stat').write_text('76 (p ) arens) S 75 ' + '0 ' * 17 + '761 0')
        (self.proc / 'status').write_text('Uid: ' + ' '.join([str(os.geteuid())] * 4))
        (self.proc / 'sessionid').write_bytes(Path('/proc/self/sessionid').read_bytes())
        (self.proc / 'environ').write_bytes(b'DISPLAY=:80.0\0XDG_SESSION_ID=lab\0')
        self.exe = self.proc / 'exe'

    def file(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy('/usr/bin/true', path)
        return path

    def check(self, entries, choices, expected):
        reason, proof = identify(76, entries, choices, proc_root=self.proc.parent)
        self.assertEqual(expected, reason)
        if proof:
            self.assertEqual(761, proof['start'])
        return proof

    def test_uid_session_and_pid_reuse_in_the_middle_of_a_match(self):
        path = self.file(self.root / 'app')
        self.exe.symlink_to(path)
        item = Installation('bin', 'one', str(path), *inode(path))
        entries, choices = [item], {'one': 'red'}
        self.assertEqual(761, start(self.proc))
        self.check(entries, choices, 'eligible')
        before = client(self.proc)
        with patch('dylathleen.session.identity.client', side_effect=[before, (762, *before[1:])]):
            self.check(entries, choices, 'changed')
        for data in (b'DISPLAY=:81', b'DISPLAY=:80\0XDG_SESSION_ID=other', b'', b'DISPLAY=:80\0DISPLAY=:80'):
            (self.proc / 'environ').write_bytes(data)
            self.check(entries, choices, 'session')
        (self.proc / 'status').write_text('Uid: 0 1 2 3')
        self.check(entries, choices, 'process')

    def test_flatpak_display_alias_requires_the_same_x_socket_screen_and_session(self):
        directory = self.root / 'sockets'
        directory.mkdir()
        remote = self.proc / 'root/tmp/.X11-unix/X99'
        remote.parent.mkdir(parents=True)
        local = directory / 'X80'
        env = self.proc / 'environ'
        env.write_bytes(b'DISPLAY=:99.0')
        with patch('dylathleen.session.identity.X_SOCKETS', directory):
            local.touch()
            remote.hardlink_to(local)
            self.assertFalse(same_session(self.proc, True))
            remote.unlink()
            local.unlink()
            with socket.socket(socket.AF_UNIX) as server:
                server.bind(str(local))
                self.assertFalse(same_session(self.proc, True))
                remote.symlink_to(local)
                self.assertFalse(same_session(self.proc, True))
                remote.unlink()
                remote.hardlink_to(local)
                self.assertTrue(same_session(self.proc, True))
                self.assertFalse(same_session(self.proc))
                for data in (b'DISPLAY=:99.1', b'DISPLAY=:99.0\0XDG_SESSION_ID=other'):
                    env.write_bytes(data)
                    self.assertFalse(same_session(self.proc, True))

    def test_snap_overlay_requires_matching_executable_and_enforced_instance(self):
        root = self.root / 'snap/demo/43'
        binary = self.file(root / 'bin/demo')
        link = root.parent / 'current'
        link.symlink_to(root)
        self.exe.symlink_to(binary)
        visible = self.proc / 'root' / binary.relative_to('/')
        visible.parent.mkdir(parents=True)
        visible.hardlink_to(binary)
        entry = Installation('snap', 'choice', str(root), *inode(root), str(link), 'demo')
        label = self.proc / 'attr/current'
        label.parent.mkdir()
        for value in ('unconfined', 'snap.other.demo (enforce)', 'snap.demo.demo (complain)'):
            label.write_text(value)
            self.check([entry], {'choice': 'red'}, 'unmatched')
        label.write_text('snap.demo.demo (enforce)')
        self.check([entry], {'choice': 'red'}, 'eligible')
        visible.unlink()
        self.file(visible)
        self.check([entry], {'choice': 'red'}, 'unmatched')

    def test_equal_classes_and_names_do_not_merge_flatpak_scopes_or_snap(self):
        (self.proc / 'root').mkdir()
        mount = self.proc / 'root/app'
        entries = []
        choices = {}
        for scope in ('user', 'system'):
            branch = self.root / scope
            deployed = branch / ('a' * 64) / 'files'
            self.file(deployed / 'bin/demo')
            (branch / 'active').symlink_to(deployed.parent)
            raw = key('flatpak', f'flatpak:{scope}:org.example.Demo:x86_64:stable', 'origin')
            choices[raw] = scope
            entries.append(Installation('flatpak', raw, str(deployed), *inode(deployed), str(branch / 'active/files')))
        rev = self.root / 'snap/demo/43'
        binary = self.file(rev / 'bin/demo')
        link = rev.parent / 'current'
        link.symlink_to(rev)
        raw = key('snap', 'demo', 'store', 'store-id')
        choices[raw] = 'snap'
        entries.append(Installation('snap', raw, str(rev), *inode(rev), str(link)))
        (self.proc / 'root' / str(self.root).lstrip('/')).parent.mkdir(parents=True, exist_ok=True)
        (self.proc / 'root' / str(self.root).lstrip('/')).symlink_to(self.root)
        self.exe.symlink_to(binary)
        self.assertEqual(raw, self.check(entries, choices, 'eligible')['key'])
        link.unlink()
        link.symlink_to('44')
        self.check(entries, choices, 'unmatched')
        for item in entries[:2]:
            root = Path(item.path)
            mount.symlink_to(root)
            evidence = 761, '/app/bin/demo', inode(root / 'bin/demo')
            with patch('dylathleen.session.identity.client', return_value=evidence):
                self.assertEqual(item.key, self.check(entries, choices, 'eligible')['key'])
                self.check(entries, {}, 'unselected')
                duplicate = replace(item, key='not-chosen')
                self.check(entries + [duplicate], choices, 'ambiguous')
                with patch('dylathleen.session.identity.client', return_value=(761, '/app/bin/demo', inode(binary))):
                    self.check(entries, choices, 'unmatched')
                Path(item.link).parent.unlink()
                self.check(entries, choices, 'unmatched')
            mount.unlink()

    def test_snap_id_revision_and_parallel_instance_need_consistent_proof(self):
        mount = self.root / 'snap'
        root = mount / 'demo/23'
        self.exe.symlink_to(self.file(root / 'app'))
        (root.parent / 'current').symlink_to(root)
        (self.proc / 'root').symlink_to('/')
        row = dict(status='active', name='demo', revision='23', id='abc')
        selected = {('demo', 'store', 'abc')}
        with patch('dylathleen.gems.snap.snap.SNAP_MOUNTS', (mount,)), \
                patch('dylathleen.gems.snap.snapd.SnapdClient') as client_type:
            api = client_type.return_value
            api.inventory_failed = False
            api.list_all_snaps.return_value = [row, dict(row, name='demo_two')]
            entries = list(snaps(selected, lambda _: None))
            self.assertEqual(1, len(entries))
            choices = {entries[0].key: 'icon'}
            attr = self.proc / 'attr/current'
            attr.parent.mkdir()
            for label in ('unconfined', 'snap.demo_two.app (enforce)', 'snap.demo.app (complain)'):
                attr.write_text(label)
                self.check(entries, choices, 'unmatched')
            attr.write_text('snap.demo.app (enforce)')
            self.check(entries, choices, 'eligible')
            for invalid in [dict(row, id='other'), dict(row, revision='24'), dict(row, status='disabled')]:
                api.list_all_snaps.return_value = [invalid]
                self.assertFalse(list(snaps(selected, lambda _: None)))
            api.list_all_snaps.return_value = [dict(row, id='', **{'install-date': 'today'})]
            self.assertEqual(1, len(list(snaps({('demo', 'local', 'today')}, lambda _: None))))

    def test_bin_registry_alias_hash_repository_and_links(self):
        file = self.file(self.root / 'tool')
        raw = key('bin', 'user', str(file), 'github.com', 'user', 'tool')
        registry = self.root / 'registry'
        record = dict(path=str(file), url='https://github.com/user/tool')

        def read(*items):
            registry.write_text(json.dumps(dict(bins={item['path']: item for item in items})))
            return list(bins(split([raw])['bin'], lambda _: None))

        with patch.dict(os.environ, BIN_CONFIG=str(registry)), patch('dylathleen.daemon.inventory.load', return_value={}):
            self.assertEqual(raw, read(record)[0].key)
            self.assertFalse(read(record, dict(record, path='$HOME/tool')))
            self.assertFalse(read(dict(record, hash='0' * 64)))
            self.assertFalse(read(dict(record, url='https://github.com/other/tool')))
            alias = self.root / 'alias'
            alias.hardlink_to(file)
            self.assertFalse(read(record))
            file.unlink()
            file.symlink_to(alias)
            self.assertFalse(read(record))

    def test_appimage_duplicate_id_and_mount_without_verified_runtime(self):
        identifier = 'a' * 32
        image = self.file(self.root / 'one/demo.AppImage')
        meta = image.with_name('data.json')
        meta.write_text(json.dumps(dict(install_id=identifier)))
        with patch('dylathleen.gems.appimage.config.AppImageConfigManager.installation_root', return_value=self.root):
            entries = list(images({(identifier,)}, lambda _: None))
            self.assertEqual(1, len(entries))
            other = self.root / 'two'
            other.mkdir()
            shutil.copy(meta, other / 'data.json')
            self.assertFalse(list(images({(identifier,)}, lambda _: None)))
        mount = self.root / '.mount_demo'
        self.exe.symlink_to(self.file(mount / 'app'))
        choices = {entries[0].key: 'icon'}
        (self.proc / 'environ').write_bytes(f'DISPLAY=:80\0APPDIR={mount}\0APPIMAGE={image}'.encode())
        (self.proc / 'root').symlink_to('/')
        (self.proc / 'mountinfo').write_text(f'11 2 0:80 / {mount} ro - fuse.demo demo ro\n')
        self.check(entries, choices, 'unmatched')
        parent = self.proc.parent / '75'
        parent.mkdir()
        (parent / 'exe').symlink_to(image)
        self.check(entries, choices, 'eligible')
        (self.proc / 'mountinfo').write_text(f'11 2 0:80 / {mount} ro - ext4 demo ro\n')
        self.check(entries, choices, 'unmatched')

    def test_detached_appimage_server_must_be_linked_to_the_open_mount_and_image(self):
        image = self.file(self.root / 'one/demo.AppImage')
        other = self.file(self.root / 'two/demo.AppImage')
        mount = self.root / '.mount_demo'
        self.exe.symlink_to(self.file(mount / 'app'))
        (self.proc / 'root').symlink_to('/')
        (self.proc / 'mountinfo').write_text(f'11 2 0:80 / {mount} ro - fuse.demo demo ro\n')
        wrapper = self.proc.parent / '75'
        server = self.proc.parent / '91'
        for process in (wrapper, server):
            (process / 'fd').mkdir(parents=True)
            for name in ('stat', 'status'):
                shutil.copy(self.proc / name, process / name)
        (wrapper / 'exe').symlink_to(self.file(mount / 'wrapper'))
        (wrapper / 'environ').write_bytes(f'APPDIR={mount}\0APPIMAGE={image}'.encode())
        (wrapper / 'fd/1023').symlink_to(mount)
        (wrapper / 'fd/3').symlink_to('pipe:[123]')
        (server / 'exe').symlink_to(image)
        (server / 'fd/3').symlink_to(image)
        (server / 'fd/4').symlink_to('pipe:[123]')
        (server / 'fd/5').symlink_to('/dev/fuse')
        entries = [Installation('AppImage', path.parent.name, str(path), *inode(path)) for path in (image, other)]
        choices = {'one': 'red', 'two': 'green'}
        self.assertEqual('one', self.check(entries, choices, 'eligible')['key'])
        for link, wrong in ((server / 'exe', other), (server / 'fd/3', other),
                            (server / 'fd/4', 'pipe:[321]'), (server / 'fd/5', '/dev/null'),
                            (wrapper / 'fd/1023', self.root), (wrapper / 'exe', other.parent / 'wrapper')):
            original = link.readlink()
            link.unlink()
            link.symlink_to(wrong)
            self.check(entries, choices, 'unmatched')
            link.unlink()
            link.symlink_to(original)
        # A direct AppRun can also own the X connection.
        (wrapper / 'fd').rename(self.proc / 'fd')
        (self.proc / 'environ').write_bytes(b'DISPLAY=:80\0' + (wrapper / 'environ').read_bytes())
        self.assertEqual('one', self.check(entries, choices, 'eligible')['key'])
        (server / 'exe').unlink()
        self.check(entries, choices, 'unmatched')

    def test_inventory_errors_do_not_validate_partial_results(self):
        def broken(*args):
            yield Installation('snap', 'key', '/snap/app', 1, 2)
            raise OSError()

        with patch.dict('dylathleen.session.inventory.LOADERS', snap=broken):
            result = collect(['', 'x', '[]', key('snap', 'app', 'store', 'id')])
        self.assertEqual(['snap'], result['errors'])
        self.assertFalse(result['entries'])

    def test_debget_requires_registration_arch_and_exclusive_dpkg_ownership(self):
        from dylathleen.gems.debget import catalogue
        from dylathleen.session.inventory import debs
        from subprocess import CompletedProcess

        files = [self.file(self.root / name) for name in ('one', 'two', 'shared', 'python3', 'script')]
        files[-1].write_text('#!/bin/sh\n')
        output = ''.join(f'demo:amd64: {path}\n' for path in files) + f'other: {files[2]}\n'
        with patch.object(catalogue, 'registered', return_value={'demo': 'github'}), \
                patch.object(catalogue, 'installed_architectures', side_effect=lambda names: dict.fromkeys(names, 'amd64')), \
                patch.object(catalogue, 'installed_files', return_value=list(map(str, files))), \
                patch('subprocess.run', return_value=CompletedProcess([], 0, stdout=output)):
            entries = list(debs({('demo', 'amd64')}, lambda _: None))
            self.assertEqual(list(map(str, files[:2])), [item.path for item in entries])
            for item in ('demo', 'arm64'), ('unknown', 'amd64'):
                self.assertFalse(list(debs({item}, lambda _: None)))

    def test_system_bin_cache_is_only_a_veto_and_offline_refresh_is_required(self):
        path = self.file(self.root / 'demo')
        record = dict(path=str(path), url='https://github.com/user/repo')
        data = dict(bins={str(path): record})
        choices = {('system', str(path), 'github.com', 'user', 'repo')}
        with patch('dylathleen.gems.bin.registry.read_registry', return_value=dict(bins={})), \
                patch('dylathleen.daemon.client.refresh', return_value=(data, 'stale')) as refresh, \
                patch('dylathleen.gems.bin.registry.check_registered_file', return_value=True):
            with self.assertRaises(ValueError):
                list(bins(choices, lambda _: None))
            refresh.assert_called_once_with(False)
            refresh.return_value = data, ''
            self.assertEqual(1, len(list(bins(choices, lambda _: None))))
            with patch('dylathleen.gems.bin.registry.read_registry', return_value=data):
                self.assertFalse(list(bins(choices, lambda _: None)))
