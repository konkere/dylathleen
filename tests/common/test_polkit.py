import os
import select
import subprocess
import sys
from unittest import TestCase
from unittest.mock import patch

from dylathleen.commons.polkit import TtyAgent


class TtyAgentTest(TestCase):
    def setUp(self):
        self.agent = TtyAgent()
        self.addCleanup(self.agent.stop)

    def test_local_launch_uses_the_existing_agent(self):
        with patch.dict(os.environ, clear=True), patch('subprocess.Popen') as spawn:
            self.agent.start()
        spawn.assert_not_called()
        self.assertFalse(self.agent.failure_hint())

    def test_ssh_without_a_controlling_terminal(self):
        with patch.dict(os.environ, SSH_CONNECTION='test'), patch('builtins.open', side_effect=OSError), \
                patch('subprocess.Popen') as spawn:
            self.agent.start()
        spawn.assert_not_called()
        self.assertIn('ssh -X -t', self.agent.failure_hint())

    def test_missing_pkttyagent(self):
        with patch.dict(os.environ, SSH_CONNECTION='test', PATH=''), patch('builtins.open'), \
                patch('os.tcgetpgrp', return_value=os.getpgrp()):
            self.agent.start()
        self.assertIn('requires pkttyagent on the SSH host', self.agent.failure_hint())

    def test_waits_for_registration_and_reaps_the_child(self):
        spawn = subprocess.Popen
        child = None

        def start_agent(command, *, pass_fds):
            nonlocal child
            self.assertEqual(command[:2], ['pkttyagent', '--process'])
            self.assertRegex(command[2], rf'^{os.getpid()},[0-9]+$')
            self.assertEqual(command[3:], ['--fallback', '--notify-fd', str(pass_fds[0])])
            child = spawn([sys.executable, '-c',
                           'import os, signal, sys, time\n'
                           'time.sleep(.05)\n'
                           'print("registered", flush=True)\n'
                           'os.close(int(sys.argv[1]))\n'
                           'signal.pause()\n', str(pass_fds[0])], pass_fds=pass_fds, stdout=subprocess.PIPE)
            self.addCleanup(child.stdout.close)
            return child

        with patch.dict(os.environ, SSH_CONNECTION='test'), patch('builtins.open'), \
                patch('os.tcgetpgrp', return_value=os.getpgrp()), patch('subprocess.Popen', side_effect=start_agent):
            self.agent.start()
        self.assertIsNone(child.poll())
        self.assertEqual(select.select([child.stdout], [], [], 0)[0], [child.stdout])
        self.assertFalse(self.agent.failure_hint())
        self.agent.stop()
        self.assertIsNotNone(child.returncode)
        with self.assertRaises(ChildProcessError):
            os.waitpid(child.pid, os.WNOHANG)
