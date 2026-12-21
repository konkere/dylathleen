"""Local icon sources are immutable snapshots. Only workers perform I/O."""
from pathlib import Path
from threading import Event
from time import monotonic
from typing import Iterator, Protocol


class RepositorySource(Protocol):
    path: Path

    def download(self, limit: int, cancelled: Event) -> bytes | None:
        ...

    def store(self, content: bytes):
        ...

    def invalid_image(self):
        ...


class LocalIcons(Protocol):
    cache_first: bool

    def candidates(self, limit: int, cancelled: Event) -> Iterator[Path | bytes]:
        ...


def confined_file(path: Path, directory: Path) -> Path | None:
    """Only follow exports and other symlinks into the selected deployment."""
    try:
        if not path.is_file():
            return None
        resolved = path.resolve(strict=True)
        if resolved.is_relative_to(directory):
            return resolved
    except (OSError, RuntimeError, ValueError):
        return None


def read_response(response, limit, cancelled, deadline):
    """Bound streamed images even without a reliable Content-Length."""
    if response.status_code != 200 or int(response.headers.get('Content-Length', 0)) > limit:
        return
    data = bytearray()
    for chunk in response.iter_content(65536):
        if cancelled.is_set() or monotonic() >= deadline or len(data) + len(chunk) > limit:
            return
        data.extend(chunk)
    return bytes(data)
