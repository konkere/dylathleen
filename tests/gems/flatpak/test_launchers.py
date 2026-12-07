import json
import os
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from dylathleen.commons.command_launcher import LauncherError, LauncherStore, command_name
from dylathleen.gems.flatpak import launchers
from dylathleen.gems.flatpak.launchers import FlatpakTarget


class FlatpakScriptTest(TestCase):
    def test_posix_launch_preserves_selection_and_arguments(self):
        extra = ('file with spaces', '', '--literal', 'a "quote" and $value', 'new\nline')
        with TemporaryDirectory() as folder:
            fake = Path(folder, "fake flatpak's command")
            fake.write_text('#!/usr/bin/python3\nimport sys, json\nprint(json.dumps(sys.argv[1:]))\n')
            fake.chmod(0o755)
            script = Path(folder, 'gedit')
            script.touch(mode=0o755)
            for scope in ('user', 'system'):
                target = FlatpakTarget(scope, 'org.gnome.gedit', 'aarch64', 'beta-1')
                for enabled, ssh, display, forwarded in (
                        (False, None, None, False), (False, 'ssh', ':10', False),
                        (True, None, ':0', False), (True, 'ssh', None, False),
                        (True, '', ':10', False), (True, 'ssh', '', False),
                        (True, 'ssh', ':10', True)):
                    with self.subTest(scope=scope, enabled=enabled, ssh=ssh, display=display):
                        with patch.object(launchers, 'FLATPAK', str(fake)):
                            script.write_text(target.script(enabled))
                        env = {'PATH': folder}
                        if ssh is not None:
                            env['SSH_CONNECTION'] = ssh
                        if display is not None:
                            env['DISPLAY'] = display
                        result = subprocess.check_output((script, *extra), env=env, text=True)
                        expected = ['run']
                        if forwarded:
                            expected.extend(launchers.SSH_OPTIONS)
                        expected.extend(('--' + scope, '--arch=aarch64', '--branch=beta-1', 'org.gnome.gedit', *extra))
                        self.assertEqual(json.loads(result), expected)

    def test_target_is_restricted_to_flatpak_deployment_fields(self):
        for key in ('bin:system:org.gnome.gedit:x86_64:stable', 'flatpak:custom:org.gnome.gedit:x86_64:stable',
                    'flatpak:user:org.gnome.gedit:x86_64:', 'flatpak:user:--command=sh:x86_64:stable',
                    'flatpak:user:org.gnome.gedit:x86_64:$(touch file)'):
            with self.subTest(key=key), self.assertRaises(LauncherError):
                FlatpakTarget.from_key(key)


class LauncherStoreTest(TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.path = self.root / '.local/bin'
        self.store = LauncherStore(self.path, os.geteuid(), self.root)
        self.creator = os.geteuid()
        self.target = FlatpakTarget('user', 'org.gnome.gedit', 'x86_64', 'stable')

    def save(self, name='gedit-test', target=None, creator=None):
        target = target or self.target
        self.store.save(name, target.key, self.creator if creator is None else creator, False,
                        target.script(), protected=())
        return self.path / name

    def test_create_view_rename_edit_and_remove(self):
        launch = self.save()
        record, = self.store.list(self.target.key, self.creator)
        self.assertEqual(record.contents, self.target.script())
        self.assertTrue(record.intact)
        self.assertEqual(launch.stat().st_mode & 0o7777, 0o755)
        self.assertEqual(subprocess.check_output(('/bin/sh', '-c', 'command -v gedit-test'),
                                                 env={'PATH': str(self.path)}, text=True).strip(), str(launch))
        self.store.save('renamed', self.target.key, self.creator, True, self.target.script(True),
                        record.name, record.revision, protected=())
        updated, = self.store.list(self.target.key, self.creator)
        self.assertTrue(updated.ssh)
        self.assertFalse(launch.exists())
        self.store.save('renamed', self.target.key, self.creator, False, self.target.script(),
                        updated.name, updated.revision, protected=())
        final, = self.store.list(self.target.key, self.creator)
        self.assertFalse(final.ssh)
        self.assertNotEqual(updated.revision, final.revision)
        with self.assertRaisesRegex(LauncherError, 'changed'):
            self.store.remove(updated.name, updated.revision, self.target.key, self.creator)
        self.store.remove(final.name, final.revision, self.target.key, self.creator)
        self.assertFalse((self.path / final.name).exists())
        self.assertEqual(list(self.path.iterdir()), [])

    def test_foreign_file_link_path_and_shell_collisions(self):
        self.path.parent.mkdir(mode=0o755)
        self.path.mkdir(mode=0o755)
        existing = self.path / 'gedit-test'
        existing.write_text('foreign contents')
        with self.assertRaisesRegex(LauncherError, 'collision'):
            self.save()
        self.assertEqual(existing.read_text(), 'foreign contents')
        existing.unlink()
        existing.symlink_to(self.root / 'absent')
        with self.assertRaisesRegex(LauncherError, 'collision'):
            self.save()
        self.assertTrue(existing.is_symlink())
        with self.assertRaisesRegex(LauncherError, 'collision'):
            self.store.save('sh', self.target.key, self.creator, False, self.target.script())
        for name in ('cd', '../gedit', '/usr/bin/gedit', '-gedit', 'ge dit', 'g' * 65, 'gedit\n'):
            with self.subTest(name=name), self.assertRaisesRegex(LauncherError, 'invalid_name'):
                command_name(name)

    def test_rename_to_foreign_file_preserves_both(self):
        old = self.save()
        record, = self.store.list(self.target.key, self.creator)
        occupied = self.path / 'occupied'
        occupied.write_text('foreign')
        with self.assertRaisesRegex(LauncherError, 'collision'):
            self.store.save(occupied.name, self.target.key, self.creator, False, self.target.script(), record.name,
                            record.revision, protected=())
        self.assertEqual(occupied.read_text(), 'foreign')
        self.assertEqual(old.read_text(), self.target.script())

    def test_refuses_symlinked_directory_and_restricts_directory_writers(self):
        other = self.root / 'other'
        other.mkdir()
        self.path.parent.mkdir()
        self.path.symlink_to(other, target_is_directory=True)
        with self.assertRaisesRegex(LauncherError, 'unsafe_directory'):
            self.save()
        self.path.unlink()
        self.path.mkdir()
        self.path.chmod(0o777)
        with self.assertRaisesRegex(LauncherError, 'unsafe_directory'):
            self.save()
        self.assertEqual(list(other.iterdir()), [])

    def test_supports_group_writable_bin_below_private_home(self):
        self.path.mkdir(parents=True)
        self.path.parent.chmod(0o775)
        self.path.chmod(0o775)
        self.assertTrue(self.save().is_file())
        self.root.chmod(0o755)
        with self.assertRaisesRegex(LauncherError, 'unsafe_directory'):
            self.save('second')

    def test_prune_preserves_modified_copied_foreign_other_deployment_and_other_creator(self):
        intact = self.save()
        modified = self.save('modified')
        modified.write_text('#!/bin/sh\nexit 0\n')
        mode = self.save('mode')
        mode.chmod(0o700)
        copy = self.root / 'copy'
        shutil.copy2(self.save('replaced'), copy)
        copy.replace(self.path / 'replaced')
        hardlinked = self.save('linked')
        os.link(hardlinked, self.root / 'extra-link')
        foreign = self.path / 'foreign'
        foreign.write_text(self.target.script())
        branch = self.save('beta', FlatpakTarget('user', self.target.id, 'x86_64', 'beta'))
        arch = self.save('other-arch', FlatpakTarget('user', self.target.id, 'aarch64', 'stable'))
        system = self.save('system-ref', FlatpakTarget('system', self.target.id, 'x86_64', 'stable'))
        other_user = self.save('other-user', creator=self.creator + 1)
        changed_record = next(row for row in self.store.list(self.target.key, self.creator) if row.name == 'modified')
        with self.assertRaisesRegex(LauncherError, 'modified'):
            self.store.remove(changed_record.name, changed_record.revision, self.target.key, self.creator)
        self.store.prune(self.target.key, self.creator)
        self.assertFalse(intact.exists())
        for path in (modified, mode, self.path / 'replaced', hardlinked, foreign, branch, arch, system, other_user):
            self.assertTrue(path.exists(), path)
