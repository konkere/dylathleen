import sys
import time
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from dylathleen.gems.bin import client
from dylathleen.gems.bin.client import BinCommand, BinError, Cancelled


class BinCommandTest(TestCase):
    def setUp(self):
        for name, value in (('POLL_INTERVAL', .02), ('QUERY_TIMEOUT', .25), ('TRANSFER_IDLE_TIMEOUT', .4)):
            patcher = patch.object(client, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_silent_transfer_can_keep_running_beyond_the_short_command_timeout(self):
        download = """
import os
import time
with open('/dev/zero', 'rb', buffering=0) as source, open(os.path.join(os.environ['TMPDIR'], 'asset'), 'wb') as asset:
    for _ in range(12):
        asset.write(source.read(8))
        time.sleep(.075)
print('complete')
"""
        scripts = (download, f'import subprocess, sys; sys.exit(subprocess.call([sys.executable, "-c", {download!r}]))')
        for script in scripts:
            with self.subTest(child=script != download), BinCommand(sys.executable) as command:
                started = time.monotonic()
                self.assertEqual((0, 'complete\n'), command.run('-c', script, transfer=True))
                self.assertGreater(time.monotonic() - started, client.TRANSFER_IDLE_TIMEOUT)
                stage = command.registry.parent
                self.assertEqual(bytes(8 * 12), (stage / 'asset').read_bytes())
            self.assertFalse(stage.exists())

    def test_short_command_has_a_deadline_even_while_emitting_output(self):
        script = 'import time\nwhile True:\n print("waiting", flush=True)\n time.sleep(.04)'
        with BinCommand(sys.executable) as command, self.assertRaisesRegex(BinError, 'finish its query'):
            command.run('-c', script)

    def test_spinner_output_does_not_keep_stalled_transfer_alive(self):
        script = 'import time\nwhile True:\n print("waiting", flush=True)\n time.sleep(.04)'
        with BinCommand(sys.executable) as command, self.assertRaisesRegex(BinError, 'made no progress'):
            command.run('-c', script, transfer=True)

    def _assert_stopped(self, pid, *, reaped=False):
        status = Path(f'/proc/{pid}/stat')
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            try:
                state = status.read_text().rsplit(')', 1)[1].split()[0]
            except (FileNotFoundError, ProcessLookupError):
                return
            if state == 'Z' and not reaped:
                return
            time.sleep(.02)
        self.fail(f'process {pid} is still present or running')

    def test_idle_deadline_stops_the_process_group_and_reaps_the_direct_child(self):
        self._stop_group(cancel=False)

    def test_cancel_stops_the_process_group_and_cleans_the_staging_directory(self):
        self._stop_group(cancel=True)

    def _stop_group(self, cancel):
        script = """
import os, subprocess, sys, time
from pathlib import Path
child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(20)'],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
staged = Path(os.environ['TMPDIR'], 'pids.tmp')
staged.write_text(f'{os.getpid()} {child.pid}')
staged.rename(staged.with_suffix(''))
time.sleep(20)
"""
        with BinCommand(sys.executable) as command:
            stage = command.registry.parent
            pids = stage / 'pids'
            if cancel:
                command.should_stop = pids.exists
                error = self.assertRaises(Cancelled)
            else:
                error = self.assertRaisesRegex(BinError, 'made no progress')
            with error:
                command.run('-c', script, transfer=True)
            leader, descendant = map(int, pids.read_text().split())
            self._assert_stopped(leader, reaped=True)
            self._assert_stopped(descendant)
        self.assertFalse(stage.exists())

    def test_cancel_before_start_never_creates_a_process(self):
        with BinCommand(sys.executable, should_stop=lambda: True) as command, \
                patch.object(client.subprocess, 'Popen') as start, self.assertRaises(Cancelled):
            command.run('-c', 'raise AssertionError()')
        start.assert_not_called()

    def test_native_meter_frames_stream_without_polluting_returned_diagnostics(self):
        from unittest.mock import Mock
        watcher = Mock()
        script = ('import os; '
                  'os.write(1, "  • Starting download of https://example.invalid/fixture.tar?private=omit\\n".encode()); '
                  'os.write(1, b"32 B / 128 B [---->____] 25.00% ? p/s ?64 B / 128 B [------>__]"); '
                  'os.write(1, b" 50.00% 8 B p/s ETA 8sWarning: 14% free\\n")')
        with BinCommand(sys.executable, watcher=watcher) as command:
            code, log = command.run('-c', script, transfer=True)
        self.assertEqual(0, code)
        self.assertEqual('• Starting download of fixture.tar\nWarning: 14% free\n', log)
        reports = [call.args[0] for call in watcher.report_progress.call_args_list if call.args[0].fraction is not None]
        self.assertEqual([.25, .5], [report.fraction for report in reports])
        self.assertEqual((64, 128, 8), (reports[-1].bytes_done, reports[-1].bytes_total, reports[-1].bytes_per_second))
