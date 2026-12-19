import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from dylathleen.gems.flatpak import flatpak
from dylathleen.gems.flatpak.controller import FlatpakManager
from dylathleen.gems.flatpak.model import FlatpakApplication


class FlatpakLaunchTest(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.command = Path(directory.name, 'flatpak')
        path = patch.dict(os.environ, PATH=directory.name)
        path.start()
        self.addCleanup(path.stop)
        self.pkg = FlatpakApplication(id='org.example.Editor', name='Editor', installed=True, installation='user',
                                      arch='x86_64', branch='beta')
        self.manager = FlatpakManager(Mock(i18n={'flatpak.launch.failed': 'Failed {0} ({1})',
                                                 'flatpak.launch.unconfirmed': 'Unconfirmed {0} ({1})'}))

    def launcher(self, script):
        self.command.write_text(f'#!{os.sys.executable}\nimport os, sys\n' + script)
        self.command.chmod(0o755)

    def test_acknowledgement_is_separate_from_output_and_later_nonzero_exit(self):
        self.launcher("""
assert sys.argv[1] == 'run'
assert sys.argv[2].startswith('--instance-id-fd=')
assert sys.argv[3:] == ['--user', '--arch=x86_64', '--branch=beta', 'org.example.Editor']
assert os.getpid() == os.getsid(0)
assert all(os.readlink(f'/proc/self/fd/{fd}') == '/dev/null' for fd in range(3))
fd = int(sys.argv[2].split('=')[1])
os.write(fd, b'12345')
os.close(fd)
os.write(1, b'normal output')
os.write(2, b'application error')
sys.exit(1)
""")
        self.manager.launch(self.pkg)
        self.assertEqual(['flatpak', 'run', '--user', '--arch=x86_64', '--branch=beta', self.pkg.id],
                         flatpak.launch_args(self.pkg))

    def test_refusal_before_instance_does_not_forward_output(self):
        self.launcher("os.write(1, b'12345')\nos.write(2, b'private stderr')\nsys.exit(1)")
        with self.assertRaises(RuntimeError) as error:
            self.manager.launch(self.pkg)
        self.assertEqual('Failed org.example.Editor/x86_64/beta (user)', str(error.exception))

    def test_launch_timeout_does_not_claim_success_or_a_definite_failure(self):
        with patch.object(flatpak, 'start_application'), patch.object(flatpak.select, 'poll') as poll:
            poll.return_value.poll.return_value = []
            with self.assertRaisesRegex(RuntimeError, 'Unconfirmed'):
                self.manager.launch(self.pkg)
            poll.return_value.poll.assert_called_once_with(10000)

    def test_missing_native_launcher_closes_both_pipe_ends(self):
        pipe = os.pipe()
        with patch.object(flatpak, 'os', wraps=os) as operating_system:
            operating_system.pipe.return_value = pipe
            with self.assertRaises(FileNotFoundError):
                self.manager.launch(self.pkg)
        for fd in pipe:
            with self.assertRaises(OSError):
                os.fstat(fd)
