from typing import List, NamedTuple, Optional, Set, Type

from dylathleen.api.abstract.model import SoftwarePackage
from dylathleen.view.qt.view_model import PackageView


def merge_installed_packages(current: List[PackageView], refreshed: List[PackageView],
                             refreshed_types: Optional[Set[Type[SoftwarePackage]]]) -> List[PackageView]:
    """Replace the refreshed types, or the whole installed list for a full refresh."""
    packages = list(refreshed)
    if refreshed_types:
        packages.extend(row for row in current if type(row.model) not in refreshed_types)

    packages.sort(key=lambda row: row.name.lower())
    return packages


class PackagePage(NamedTuple):
    packages: List[PackageView]
    index: int
    last_index: int
    first_item: int
    last_item: int
    total: int


def paginate_packages(packages: List[PackageView], index: int, limit: int) -> PackagePage:
    total = len(packages)
    size = limit if limit > 0 else max(total, 1)
    last_index = max(0, (total - 1) // size)
    index = max(0, min(index, last_index))
    start = index * size
    end = min(start + size, total)
    return PackagePage(packages[start:end], index, last_index, start + 1 if total else 0, end, total)
