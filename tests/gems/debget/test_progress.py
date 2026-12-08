import io
import json
import os
import subprocess
import sys
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from dylathleen.api.progress import Phase
from dylathleen.daemon import operations
from dylathleen.gems.debget import client, privileged


class DebGetProgressTest(TestCase):
    def test_wget_and_curl_formats_from_supported_versions(self):
        old = 'fixture.deb  25%[====>                ]   2.00M  512KB/s    eta 9s'
        fallback = 'fixture.deb     [ <=>                  ]  12.62K  --.-KB/s'
        new = '##################                                        31.7%'
        self.assertEqual({'bytes_done': 2097152, 'percent': 25, 'bytes_per_second': 524288},
                         privileged.wget_measurement(old))
        self.assertEqual({'bytes_done': 12922}, privileged.wget_measurement(fallback))
        self.assertEqual({'percent': 31.7}, privileged.curl_measurement(new))
        self.assertEqual({}, privileged.curl_measurement('#=#=#'))
        for diagnostic in ('warning: foo is already 99%', 'curl: (22) The requested URL returned error: 404',
                           '2026-12-08 (1.2 MB/s) - download failed'):
            self.assertIsNone(privileged.wget_measurement(diagnostic))
            self.assertIsNone(privileged.curl_measurement(diagnostic))

    def test_native_apt_reads_a_dedicated_status_descriptor(self):
        command = subprocess.Popen

        def start(args, **kwargs):
            self.assertIn('quiet::NoUpdate=true', args)
            fd = kwargs['pass_fds'][0]
            self.assertIn(f'APT::Status-Fd={fd}', args)
            child = ('import os; os.write(' + str(fd) +
                     ', b"dlstatus:1:22.5:Retrieving: file\\npmstatus:fixture:75:Configuring fixture\\n")')
            return command([sys.executable, '-c', child], **kwargs)

        with (patch.dict(os.environ, {privileged.PROGRESS_FD: 'unused'}),
              patch.object(subprocess, 'Popen', side_effect=start),
              patch.object(privileged, 'report_progress') as report):
            self.assertEqual(0, privileged.run_apt(['/usr/bin/apt-get', '-y', 'install', 'fixture'], privileged.ENV))
        self.assertEqual([('downloading', 22.5), ('applying', 75)],
                         [(call.args[0], call.kwargs['percent']) for call in report.call_args_list])
        self.assertEqual('Retrieving: file', report.call_args_list[0].kwargs['detail'])

    def test_dedicated_pipe_distinguishes_telemetry_from_terminal_output(self):
        value = {'event': 'progress', 'v': 1, 'phase': 'downloading', 'percent': 46}
        frame = json.dumps(value).encode()
        raw = privileged.MARKER.encode() + frame
        peer = Mock()
        proc = SimpleNamespace(stdout=None, stdin=io.BytesIO())
        with patch.object(operations, 'debget_output', return_value=iter(
                [(False, raw), (True, frame), (False, b'Do you agree to the fixture EULA?'),
                 (False, b'Warning: 14% free'), (False, b'test-secret'), (True, b'{broken')])):
            operations.transfer_debget_output(proc, None, peer, io.BytesIO(b'1\n'), 'test-secret')
        self.assertEqual(b'1\n', proc.stdin.getvalue())
        sent = [call.args[0] for call in peer.sendall.call_args_list]
        self.assertEqual([b'> ' + raw, raw, b'Do you agree to the fixture EULA?',
                          b'Warning: 14% free', b'[redacted]'], [line.rstrip(b'\n') for line in sent])

    def test_frame_decoder_and_validation(self):
        frames = privileged.OutputFrames()
        self.assertEqual([], frames.feed('naï'.encode()[:-1]))
        self.assertEqual([b'na\xc3\xafve', b'one'], frames.feed(b'\xafve\rone\r\nlast'))
        self.assertEqual([b'last'], frames.feed(b''))
        self.assertIsNone(client.native_progress({'v': 2, 'phase': 'downloading'}))
        progress = client.native_progress({'v': 1, 'phase': 'downloading', 'percent': float('nan'),
                                           'bytes_done': 5, 'bytes_total': 20, 'bytes_per_second': -1})
        self.assertIs(Phase.DOWNLOADING, progress.phase)
        self.assertEqual(.25, progress.fraction)
        self.assertIsNone(progress.bytes_per_second)

    def test_scoped_added_apt_repository_supports_both_native_formats(self):
        for suffix in ('list', 'sources'):
            with self.subTest(suffix=suffix), patch.object(privileged, 'secure') as secure:
                path = f'fixture.{suffix}'
                command = ['update', '-o', 'Dir::Etc::sourcelist=sources.list.d/' + path,
                           '-o', 'Dir::Etc::sourceparts=-', '-o', 'APT::Get::List-Cleanup=0']
                plan, _ = privileged.apt_plan(command, {'fixture'}, 'install')
                self.assertEqual('APT::Update::Error-Mode=any', plan[-1])
                self.assertEqual(path, secure.call_args.args[0].name)
                with self.assertRaises(privileged.DebGetError):
                    privileged.apt_plan(command, {'fixture'}, 'show')

    def test_curl_credentials_are_scoped_to_native_github_api_shape(self):
        github = ['--disable', '--silent', '--show-error', '--location', '--connect-timeout', '30',
                  '--max-time', '60', '--config', '-', '--dump-header', '/run/headers',
                  '--output', '/run/body', '--write-out', '%{http_code}']
        with patch.dict(os.environ, {'DG_CURL_CONFIG': '/run/private/curlrc'}), \
                patch.object(subprocess, 'call', return_value=0) as call:
            privileged.curl([*github, 'https://api.github.com/repos/example/app/releases'])
            self.assertIn('/run/private/curlrc', call.call_args.args[0])
            self.assertIn('--max-redirs', call.call_args.args[0])
            privileged.curl([*github, 'https://example.com/download'])
            self.assertNotIn('/run/private/curlrc', call.call_args.args[0])

    def test_dpkg_database_frames_are_filtered_only_inside_the_guarded_apt_phase(self):
        def event(kind):
            return privileged.MARKER.encode() + json.dumps({'event': kind}).encode()

        start = event('apt-running')
        finish = event('apt-finished')
        frame = b'(Reading database ... 5%'
        final = b'(Reading database ... 586935 files and directories currently installed.)'
        warning = b"dpkg: warning: missing 'Maintainer' field"
        other = b'(Reading database ... 100% complete after retry)'
        peer = Mock()
        proc = SimpleNamespace(stdout=None, stdin=io.BytesIO())
        records = [frame, start, b'(Reading database ...', frame, b'(Reading database ... 100%',
                   final, warning, other, b'0.2%', finish, frame]
        with patch.object(operations, 'debget_output', return_value=iter((False, record) for record in records)):
            operations.transfer_debget_output(proc, None, peer, io.BytesIO(), '')
        sent = [call.args[0].rstrip(b'\n') for call in peer.sendall.call_args_list]
        self.assertEqual([frame, start, final, warning, other, b'0.2%', finish, frame], sent)

    def test_empty_padded_curl_meter_is_measured_only_on_guarded_stderr(self):
        proc = Mock()
        proc.stderr.read1.side_effect = [
            b'\r' + b' ' * 74 + b'0.2%\r' + b' ' * 74 + b'0.3%\r',
            b'0.2%\ncurl: (22) The requested URL returned error: 404\n', b'',
        ]
        proc.wait.return_value = 22
        captured = io.BytesIO()
        with (patch.dict(os.environ, {privileged.PROGRESS_FD: 'unused'}),
              patch.object(subprocess, 'Popen') as launch,
              patch.object(privileged, 'report_progress') as report,
              patch.object(privileged.sys, 'stderr', SimpleNamespace(buffer=captured))):
            launch.return_value.__enter__.return_value = proc
            args = ['--disable', '--fail', '--progress-bar', '--output', '/tmp/fixture', 'https://example.invalid/deb']
            self.assertEqual(22, privileged.curl(args))
        self.assertEqual([0.2, 0.3], [call.kwargs['percent'] for call in report.call_args_list if 'percent' in call.kwargs])
        self.assertEqual(b'0.2%\ncurl: (22) The requested URL returned error: 404\n', captured.getvalue())
        self.assertIsNone(privileged.curl_measurement(' ' * 74 + '0.2%'))
