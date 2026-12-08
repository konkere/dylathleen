"""Invoke bin with a private, single-entry registry and closed stdin."""
import codecs
import json
import os
import re
import selectors
import signal
import stat
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit
from tempfile import TemporaryDirectory

from dylathleen.api.progress import Phase, Progress
from dylathleen.gems.bin.registry import BinError, config_path, read_registry, transact

QUERY_TIMEOUT = 60
TRANSFER_IDLE_TIMEOUT = 180
POLL_INTERVAL = 0.25

_SIZE = r'[0-9]{1,12}(?:\.[0-9]{1,5})? (?:[kKMGT]i?B|B)'
_DURATION = r'(?:[0-9]+(?:\.[0-9]+)?(?:ns|µs|ms|s|m|h))+'
_METER = re.compile(
    rf'(?P<done>{_SIZE})(?: / (?P<total>{_SIZE}))? +\[[-_<> =]+\] (?P<percent>\?|\d{{1,3}}(?:\.\d+)?)% '
    rf'(?P<rate>{_SIZE}|\?) p/s (?:\?|(?:ETA )?-?{_DURATION})'
)
_SEP = re.compile(r'[\r\n]+')
_ANSI = re.compile(r'\x1b\[[0-?]*[ -/]*[@-~]')
_OUTPUT_LIMIT = 256 * 1024


def _bytes(value):
    count, unit = value.split()
    power = 'BKMGT'.index(unit[0].upper())
    return round(float(count) * (1024 if 'i' in unit else 1000) ** power)


class TransferOutput:
    """Parse bin's pb.Full frames, including adjacent frames with no newline."""
    def __init__(self, watcher):
        self.watcher = watcher
        self.decoder = codecs.getincrementaldecoder('utf-8')(errors='replace')
        self.pending = ''
        self.diagnostics = ''

    def _log(self, line):
        line = _ANSI.sub('', line).strip()
        if not line:
            return
        if 'Starting download of ' in line:
            raw_url = line.split('Starting download of ', 1)[1]
            try:
                label = urlsplit(raw_url).path.rsplit('/', 1)[-1]
            except ValueError:
                label = ''
            self.watcher.report_progress(Progress(Phase.DOWNLOADING, detail=label))
            line = line.split('Starting download of ', 1)[0] + 'Starting download of ' + label
        elif line.startswith('• Copying '):
            self.watcher.report_progress(Progress(Phase.EXTRACTING))
        self.watcher.print(line)
        self.diagnostics = (self.diagnostics + line + '\n')[-_OUTPUT_LIMIT:]

    def feed(self, block, final=False):
        self.pending += self.decoder.decode(block, final=final)
        while self.pending:
            frame = _METER.search(self.pending)
            separator = _SEP.search(self.pending)
            if frame and (not separator or frame.start() < separator.start()):
                self._log(self.pending[:frame.start()])
                total = _bytes(frame['total']) if frame['total'] else None
                percent = float(frame['percent']) if total and frame['percent'] != '?' else None
                rate = _bytes(frame['rate']) if frame['rate'] != '?' else None
                self.watcher.report_progress(Progress(Phase.DOWNLOADING, percent=percent,
                                                      bytes_done=_bytes(frame['done']),
                                                      bytes_total=total, bytes_per_second=rate))
                self.pending = self.pending[frame.end():]
            elif separator:
                self._log(self.pending[:separator.start()])
                self.pending = self.pending[separator.end():]
            else:
                if final or len(self.pending) > _OUTPUT_LIMIT:
                    self._log(self.pending)
                    self.pending = ''
                break



class ChoiceRequired(BinError):
    pass


class Cancelled(BinError):
    pass


@dataclass(frozen=True)
class Update:
    version: str
    url: str


def literal_pattern(name):
    return re.sub(r'([*?\[\]\\])', r'\\\1', name)


class BinCommand:
    def __init__(self, executable, entry=None, should_stop=None, watcher=None):
        self.executable = executable
        self.entry = entry
        self.should_stop = should_stop
        self.watcher = watcher

    def __enter__(self):
        self.temp = TemporaryDirectory(prefix='dylathleen-bin-')
        folder = Path(self.temp.name)
        self.registry = folder / 'config.json'
        self.target = folder / 'binary'
        self.registry.write_text(json.dumps({'default_path': str(folder), 'bins': {
            str(self.target): {**self.entry, 'path': str(self.target)}
        } if self.entry else {}}))
        return self

    def __exit__(self, *args):
        self.temp.cleanup()

    def _check_cancelled(self):
        if self.should_stop and self.should_stop():
            raise Cancelled()

    @staticmethod
    def _io_activity(pid):
        # A progress bar can redraw while a download is stalled. Count reads and
        # storage writes, excluding writes to the output pipe.
        pending = {pid}
        seen = set()
        activity = {}
        while pending:
            process = pending.pop()
            seen.add(process)
            path = Path(f'/proc/{process}')
            try:
                counts = dict(line.split(':', 1) for line in (path / 'io').read_text().splitlines())
                activity[process] = (int(counts['rchar']), int(counts['write_bytes']))
            except (OSError, ValueError, KeyError):
                pass
            try:
                children_files = list((path / 'task').glob('*/children'))
            except OSError:
                continue
            for children in children_files:
                try:
                    pending.update(int(child) for child in children.read_text().split())
                except (OSError, ValueError):
                    pass
            pending.difference_update(seen)
        return activity or None

    def _read_output(self, proc, transfer):
        output = bytearray()
        stream = TransferOutput(self.watcher) if transfer and self.watcher is not None else None
        if stream is not None:
            self.watcher.report_progress(Progress(Phase.DOWNLOADING))
        last_activity = started = time.monotonic()
        activity = self._io_activity(proc.pid) if transfer else None
        with selectors.DefaultSelector() as selector:
            selector.register(proc.stdout, selectors.EVENT_READ)
            while selector.get_map() or proc.poll() is None:
                self._check_cancelled()
                for key, _ in selector.select(POLL_INTERVAL):
                    block = os.read(key.fd, 65536)
                    if block:
                        if stream is None:
                            output.extend(block)
                        else:
                            stream.feed(block)
                        if activity is None:
                            last_activity = time.monotonic()
                    else:
                        selector.unregister(key.fileobj)
                if not selector.get_map() and proc.poll() is not None:
                    break
                now = time.monotonic()
                if transfer:
                    current_activity = self._io_activity(proc.pid)
                    if current_activity is not None and current_activity != activity:
                        activity = current_activity
                        last_activity = now
                    if now - last_activity >= TRANSFER_IDLE_TIMEOUT:
                        raise BinError(f'bin made no progress for {TRANSFER_IDLE_TIMEOUT} seconds.')
                elif now - started >= QUERY_TIMEOUT:
                    raise BinError(f'bin did not finish its query within {QUERY_TIMEOUT} seconds.')
        self._check_cancelled()
        if stream is not None:
            stream.feed(b'', final=True)
            return stream.diagnostics
        return output.decode(errors='replace').replace('\r\n', '\n').replace('\r', '\n')

    def run(self, *args, transfer=False):
        self._check_cancelled()
        env = {**os.environ, 'BIN_CONFIG': str(self.registry), 'NO_COLOR': '1',
               'TMPDIR': str(self.registry.parent)}
        env.pop('CI', None)
        with subprocess.Popen([self.executable, *args], env=env, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True) as proc:
            try:
                output = self._read_output(proc, transfer)
            except BaseException:
                if proc.returncode is None:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                raise
        return proc.returncode, output

    def check(self):
        code, output = self.run('update', '--dry-run')
        if code == 0:
            return None
        if code == 3:
            match = re.search(re.escape(str(self.target)) + r' .*? -> (.+?) \((.*)\)\s*$', output, re.M)
            if match:
                return Update(*match.groups())
        raise BinError(output.strip() or f'bin update --dry-run exited with status {code}')

    def _execute(self, *args, transfer=False):
        code, output = self.run(*args, transfer=transfer)
        # Upstream may accept its default choice on EOF and exit successfully.
        if ('Select an option' in output or 'Could not find any compatible files' in output
                or 'no files found in tar archive' in output.lower()
                or 'no files found in zip archive' in output.lower()):
            raise ChoiceRequired(output.strip())
        if code:
            raise BinError(output.strip() or f'bin {args[0]} exited with status {code}')
        return read_registry(self.registry)['bins'].get(str(self.target))

    def install(self, url, asset, member=None):
        pattern = literal_pattern(asset)
        if member:
            pattern += '/' + literal_pattern(member)
        entry = self._execute('install', '--all', '--name', pattern, '--', url, str(self.target), transfer=True)
        if not entry or entry.get('selected_asset') != asset or (member and entry.get('package_path') != member):
            raise BinError('bin did not select the requested release file.')
        return entry

    def update(self):
        entry = self._execute('update', '--yes', transfer=True)
        if not entry or not self.target.is_file():
            raise BinError('bin did not install an update. Refresh and retry.')
        return entry

    def set_state(self, command):
        # getBinPath requires an executable existing at an absolute path.
        # bin acts only on this placeholder and the temporary registry.
        self.target.touch()
        self.target.chmod(0o700)
        entry = self._execute(command, str(self.target))
        if (command == 'remove' and entry is not None
                or command != 'remove' and (not entry or bool(entry.get('pinned')) != (command == 'pin'))):
            raise BinError(f'bin did not complete {command}.')
        return entry


class BinRegistry:
    def __init__(self, system=False):
        self.system = system

    def _call(self, request, artifact=None, password=None):
        if not self.system:
            if artifact is None:
                return transact(config_path(), request)
            with artifact.open('rb') as source:
                return transact(config_path(), request, source)

        from dylathleen.daemon.client import AuthorizationDenied, change_bin, refresh
        try:
            if request['operation'] == 'read':
                data, error = refresh(False)
                if error:
                    raise BinError(error)
                return {'bins': data.get('bins', {})}
            return change_bin(request, artifact)
        except AuthorizationDenied:
            raise
        except Exception as error:
            raise BinError(str(error)) from error

    def read(self, password=None):
        return self._call({'operation': 'read'}, password=password)

    def save(self, key, expected, entry, directory, artifact=None, password=None, replace_hash=None):
        return self._call({'operation': 'entry', 'key': key, 'expected': expected, 'entry': entry,
                           'directory': str(directory), 'artifact': artifact is not None, 'replace_hash': replace_hash,
                           'mode': stat.S_IMODE(artifact.stat().st_mode) if artifact is not None else None},
                          artifact, password)

    def migrate(self, directory, password=None):
        return self._call({'operation': 'migrate', 'directory': str(directory)}, password=password)
