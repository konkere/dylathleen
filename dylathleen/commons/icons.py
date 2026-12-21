"""Local icon sources are immutable snapshots. Only workers perform I/O."""
from pathlib import Path
from threading import Event
from typing import Iterator, Protocol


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
