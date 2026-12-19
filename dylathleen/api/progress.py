"""Measurements for one phase and outcomes for an approved package queue."""
from collections import Counter
from dataclasses import dataclass
from enum import Enum
from math import isfinite


class Phase(str, Enum):
    PREPARING = 'preparing'
    CONFIRMING = 'confirming'
    AUTHORIZING = 'authorizing'
    DOWNLOADING = 'downloading'
    VERIFYING = 'verifying'
    EXTRACTING = 'extracting'
    APPLYING = 'applying'
    FINALIZING = 'finalizing'
    WAITING = 'waiting'
    ROLLING_BACK = 'rolling_back'


class StopMode(str, Enum):
    AFTER_CURRENT = 'after_current'
    OBSERVATION = 'observation'


class Outcome(str, Enum):
    SUCCESS = 'success'
    FAILED = 'failed'
    SKIPPED = 'skipped'
    CANCELLED = 'cancelled'
    UNKNOWN = 'unknown'


@dataclass(frozen=True)
class Progress:
    phase: Phase
    label: str = ''
    detail: str = ''
    percent: float | None = None
    bytes_done: int | None = None
    bytes_total: int | None = None
    bytes_per_second: float | None = None
    estimated_total: bool = False
    stop_mode: StopMode | None = None
    # Only for an explicit whole-item measurement. Phase telemetry never implies this.
    operation_fraction: float | None = None

    @property
    def fraction(self) -> float | None:
        if self.percent is not None and isfinite(self.percent) and 0 <= self.percent <= 100:
            return self.percent / 100
        if not self.estimated_total and self.bytes_done is not None and self.bytes_total:
            if 0 <= self.bytes_done <= self.bytes_total:
                return self.bytes_done / self.bytes_total
        return None


@dataclass(frozen=True)
class QueueProgress:
    total: int
    succeeded: int = 0
    failed: int = 0
    skipped: int = 0
    cancelled: int = 0
    unknown: int = 0
    active_count: int | None = None

    @property
    def completed(self):
        return self.total - self.pending

    @property
    def processed(self):
        return self.succeeded + self.failed + self.skipped

    @property
    def pending(self):
        return self.total - self.processed - self.cancelled - self.unknown


@dataclass(frozen=True)
class ProgressEvent:
    run: object
    current: Progress
    queue: QueueProgress | None
    sequence: int


def package_key(package):
    identity_provider = getattr(package, 'get_view_identity', None)
    if identity_provider is not None:
        identity = identity_provider()
        return type(package), identity if identity is not None else (id(package),)
    return (package.gem_name, package.id, getattr(package, 'installation', None),
            getattr(package, 'ref', None), getattr(package, 'origin', None), getattr(package, 'key', None))


class OperationQueue:
    def __init__(self, packages):
        self._outcomes = dict.fromkeys(map(package_key, packages))
        self.active = ()

    def finish(self, packages, outcome):
        for key in map(package_key, packages):
            if key in self._outcomes and self._outcomes[key] is None:
                self._outcomes[key] = outcome

    def successful_keys(self):
        return {key for key, outcome in self._outcomes.items() if outcome is Outcome.SUCCESS}

    def snapshot(self):
        count = Counter(self._outcomes.values())
        active = sum(self._outcomes.get(key) is None for key in set(map(package_key, self.active))
                     if key in self._outcomes)
        return QueueProgress(len(self._outcomes), count[Outcome.SUCCESS], count[Outcome.FAILED],
                             count[Outcome.SKIPPED], count[Outcome.CANCELLED], count[Outcome.UNKNOWN],
                             active if self.active else None)
