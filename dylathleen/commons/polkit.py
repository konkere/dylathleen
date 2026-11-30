"""Process-scoped fallback authentication for the GUI's SSH terminal."""
import os
import select
import subprocess
from pathlib import Path


class TtyAgent:
    def __init__(self):
        self._process = None
        self._diagnostic = ''

    def start(self):
        self._diagnostic = ''
        if not os.environ.get('SSH_CONNECTION'):
            return

        try:
            with open('/dev/tty', 'r+b', buffering=0) as tty:
                foreground = os.tcgetpgrp(tty.fileno()) == os.getpgrp()
        except OSError:
            foreground = False
        if not foreground:
            self._diagnostic = ('Polkit terminal authentication requires a foreground SSH session with a TTY. '
                                'Connect with ssh -X -t and run Dylath-Leen in the foreground.')
            return

        try:
            # Field 22 of /proc/self/stat follows the parenthesized command name.
            start_time = Path('/proc/self/stat').read_text().rsplit(')', 1)[1].split()[19]
            subject = f'{os.getpid()},{start_time}'
            reader, writer = os.pipe()
            try:
                try:
                    self._process = subprocess.Popen(
                        ['pkttyagent', '--process', subject, '--fallback', '--notify-fd', str(writer)],
                        pass_fds=(writer,))
                finally:
                    os.close(writer)
                poller = select.poll()
                poller.register(reader, select.POLLIN)
                # pkttyagent closes the descriptor on registration. It also closes on process exit.
                if poller.poll(5000) and not os.read(reader, 1) and self._process.poll() is None:
                    return
            finally:
                os.close(reader)
        except FileNotFoundError as error:
            if error.filename == 'pkttyagent':
                self._diagnostic = 'Polkit terminal authentication requires pkttyagent on the SSH host.'
                return
        except OSError:
            pass

        self.stop()
        self._diagnostic = 'The Polkit terminal agent could not register. Check the SSH terminal for details.'

    def failure_hint(self):
        process = self._process
        if process is not None and process.poll() is not None:
            return 'The Polkit terminal agent exited. Check the SSH terminal for details.'
        return self._diagnostic

    def stop(self):
        process = self._process
        if process is None:
            return
        self._process = None
        process.terminate()
        try:
            process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


tty_agent = TtyAgent()
