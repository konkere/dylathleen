import os
import subprocess
import sys
from unittest import TestCase
from unittest.mock import patch

from dylathleen.commons.system import ProcessHandler, SimpleProcess, SUDO_PROMPT
from dylathleen.view.core.timeshift import read_created_snapshots


class SimpleProcessTest(TestCase):
    def test_only_the_application_sudo_prompt_is_removed(self):
        body = '[sudo] пароль пользователя: [sudo] unexpected\nобновлено\n'
        process = SimpleProcess((sys.executable, '-c', f'print({(SUDO_PROMPT + body)!r}, end="")'))
        process.uses_sudo = True
        lines = []
        self.assertEqual(ProcessHandler().handle_simple(process, lines.append), (True, body))
        self.assertEqual(lines, body.splitlines())
        self.assertTrue(process.instance.stdout.closed)

    def test_exit_status_and_existing_output_rules_are_preserved(self):
        script = 'import sys; print("[sudo] unexpectedly formatted"); sys.exit(7)'
        for kwargs, expected in (({}, False), ({'expected_code': 7}, True),
                                 ({'wrong_error_phrases': {'unexpectedly formatted'}}, True),
                                 ({'success_phrases': {'formatted'}, 'error_phrases': {'unexpectedly'}}, False)):
            with self.subTest(kwargs=kwargs):
                process = SimpleProcess((sys.executable, '-c', script), **kwargs)
                self.assertEqual(ProcessHandler().handle_simple(process),
                                 (expected, '[sudo] unexpectedly formatted\n'))

    def test_callback_failure_terminates_and_reaps_the_child(self):
        process = SimpleProcess((sys.executable, '-uc', 'import time; print("started"); time.sleep(20)'))

        def broken_callback(_):
            raise RuntimeError('watcher failed')

        with self.assertRaisesRegex(RuntimeError, 'watcher failed'):
            ProcessHandler().handle_simple(process, broken_callback)
        self.assertTrue(process.instance.stdout.closed)
        with self.assertRaises(ChildProcessError):
            os.waitpid(process.instance.pid, os.WNOHANG)

    def test_command_timeout_reaps_the_child(self):
        process = SimpleProcess((sys.executable, '-c', 'import time; time.sleep(20)'))
        with self.assertRaises(subprocess.TimeoutExpired):
            ProcessHandler().handle_simple(process, timeout=0.1)
        self.assertTrue(process.instance.stdout.closed)
        with self.assertRaises(ChildProcessError):
            os.waitpid(process.instance.pid, os.WNOHANG)

    def test_timeshift_drains_both_pipes_before_waiting(self):
        source = ('import sys; sys.stderr.write("warning " * 16384); '
                  'print("x" * 131072); print("1 > 2026-12-02_12-00-00   O   <dylathleen>")')
        with subprocess.Popen((sys.executable, '-c', source), stdout=subprocess.PIPE, stderr=subprocess.PIPE) as child, \
                patch('dylathleen.view.core.timeshift.new_root_subprocess', return_value=child) as start:
            self.assertEqual(list(read_created_snapshots('fixture')), ['2026-12-02_12-00-00'])
        start.assert_called_once_with(cmd=('timeshift', '--list'), root_password='fixture')
