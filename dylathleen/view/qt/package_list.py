from typing import List, Optional, Set, Type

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
