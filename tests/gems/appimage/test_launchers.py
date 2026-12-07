import json
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from dylathleen.commons.command_launcher import LauncherError
from dylathleen.gems.appimage import launchers
from dylathleen.gems.appimage.launchers import AppImageTarget, run_appimage


class AppImageLauncherTest(TestCase):
    def test_posix_ssh_environment_and_unchanged_local_arguments(self):
        target = AppImageTarget('a' * 32)
        arguments = ('--', '--literal', 'two words', '', "a 'quote' and $value")
        with TemporaryDirectory() as folder:
            fake = Path(folder, "fake AppImage's CLI")
            fake.write_text('#!/usr/bin/python3\nimport sys, json, os\n'
                            'from dylathleen.cli.cli_args import read\n'
                            'args = read()\n'
                            'print(json.dumps([args.owner, args.install_id, args.arguments, '
                            'os.getenv("GDK_BACKEND"), os.getenv("QT_QPA_PLATFORM")]))\n')
            fake.chmod(0o755)
            script = Path(folder, 'foo')
            script.touch(mode=0o755)
            for enabled, ssh, display, forwarded in (
                    (False, None, None, False), (False, 'ssh', ':10', False),
                    (True, None, ':0', False), (True, '', ':10', False),
                    (True, 'ssh', None, False), (True, 'ssh', '', False),
                    (True, 'ssh', ':10', True)):
                with self.subTest(enabled=enabled, ssh=ssh, display=display):
                    with patch.object(launchers, 'CLI', str(fake)):
                        contents = target.script(enabled, 701)
                    self.assertNotIn('--socket', contents)
                    self.assertNotIn('--share', contents)
                    self.assertNotIn('--nosocket', contents)
                    script.write_text(contents)
                    env = {'PYTHONPATH': str(Path.cwd()), 'PYTHONDONTWRITEBYTECODE': '1',
                           'GDK_BACKEND': 'custom-gdk', 'QT_QPA_PLATFORM': 'custom-qt'}
                    if ssh is not None:
                        env['SSH_CONNECTION'] = ssh
                    if display is not None:
                        env['DISPLAY'] = display
                    result = subprocess.check_output((script, *arguments), env=env, text=True)
                    gdk, qt = ('x11', 'xcb') if forwarded else ('custom-gdk', 'custom-qt')
                    self.assertEqual(json.loads(result), [701, target.install_id, list(arguments), gdk, qt])

    def test_other_user_or_root_never_reads_an_installation(self):
        with (patch.object(launchers.os, 'getuid', return_value=701),
              patch.object(launchers.os, 'geteuid', return_value=701),
              patch.object(launchers, 'AppImageConfigManager') as config):
            with self.assertRaisesRegex(LauncherError, 'appimage_foreign_user'):
                run_appimage(702, 'a' * 32, ())
            with self.assertRaisesRegex(LauncherError, 'appimage_foreign_user'):
                run_appimage(0, 'a' * 32, ())
            config.assert_not_called()

    def test_ambiguous_identifier_and_external_symlinks_are_not_executed(self):
        with TemporaryDirectory() as folder:
            root = Path(folder, 'installed')
            target = AppImageTarget('a' * 32)
            one, two = root / 'one', root / 'two'
            outside = Path(folder, 'outside')
            outside.touch(mode=0o755)
            for directory in (one, two):
                directory.mkdir(parents=True)
                (directory / 'data.json').write_text(json.dumps({'install_id': target.install_id}))
                (directory / 'Demo.AppImage').symlink_to(outside)
            with self.assertRaises(LauncherError):
                target.executable(root)
            (two / 'data.json').unlink()
            with self.assertRaises(ValueError):
                target.executable(root)
