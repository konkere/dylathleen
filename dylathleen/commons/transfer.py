"""Report byte counters from streams owned by Dylath-Leen."""
from time import monotonic

from dylathleen.api.progress import Phase, Progress


def response_size(headers):
    length = headers.get('Content-Length', '')
    if (headers.get('Content-Encoding', 'identity').lower() == 'identity'
            and headers.get('Transfer-Encoding', 'identity').lower() == 'identity'
            and length.isascii() and length.isdecimal() and len(length) <= 16):
        return int(length) or None
    return None


class TransferProgress:
    def __init__(self, watcher, total, label='', phase=Phase.DOWNLOADING, clock=monotonic):
        self.watcher = watcher
        self.total = total
        self.label = label
        self.phase = phase
        self.clock = clock
        self._time = self.clock()
        self._bytes = 0
        self._speed = None
        self._emit(0)

    def update(self, done, *, final=False):
        if done == self._bytes:
            return
        now = self.clock()
        elapsed = now - self._time
        if elapsed < .25 and not final and done != self.total:
            return
        if self.phase is Phase.DOWNLOADING and elapsed >= .25:
            self._speed = (done - self._bytes) / elapsed
        self._bytes, self._time = done, now
        self._emit(done)

    def _emit(self, done):
        self.watcher.report_progress(Progress(self.phase, self.label, bytes_done=done, bytes_total=self.total,
                                             bytes_per_second=self._speed))
