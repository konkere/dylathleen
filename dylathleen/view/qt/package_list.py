from typing import List, NamedTuple, Optional, Set, Type

from dylathleen.api.abstract.model import SoftwarePackage
from dylathleen.view.qt.commons import new_pkgs_info, sort_packages, update_info
from dylathleen.view.qt.view_model import PackageKey, PackageView, package_view_key
from dylathleen.view.util.translation import I18n


ALL_PACKAGE_TYPES = 'any'


def merge_installed_packages(current: List[PackageView], refreshed: List[PackageView],
                             refreshed_types: Optional[Set[Type[SoftwarePackage]]]) -> List[PackageView]:
    """Replace the refreshed types, or the whole installed list for a full refresh."""
    packages = list(refreshed)
    if refreshed_types:
        packages.extend(row for row in current if type(row.model) not in refreshed_types)

    packages.sort(key=lambda row: row.name.lower())
    return packages


def _result_key(model: SoftwarePackage) -> PackageKey | int:
    return package_view_key(model) or id(model)


def apply_installed_changes(current: list[PackageView], installed: list[SoftwarePackage],
                            removed: list[SoftwarePackage], i18n: I18n,
                            excluded_updates: set[PackageKey]) -> list[PackageView]:
    removed_keys = {_result_key(model) for model in removed}
    excluded_updates.difference_update(key for key in removed_keys if isinstance(key, PackageKey))
    replacements = {_result_key(model): PackageView(model, i18n, excluded_updates) for model in installed}
    installed_keys = set(replacements)
    packages = []
    for row in current:
        key = _result_key(row.model)
        if row.key in installed_keys or key in installed_keys:
            replacement = replacements.pop(row.key if row.key in installed_keys else key, None)
            if replacement is not None:
                packages.append(replacement)
        elif row.key not in removed_keys and key not in removed_keys:
            packages.append(row)

    packages.extend(replacements.values())
    return sorted(packages, key=lambda row: row.name.lower())


def apply_search_changes(current: list[PackageView], source: Optional[PackageView], installed: list[SoftwarePackage],
                         removed: list[SoftwarePackage]) -> list[PackageView]:
    installed_by_key = {_result_key(model): model for model in installed}
    removed_by_key = {_result_key(model): model for model in removed}
    promoted, remaining = {}, []
    for row in current:
        key = _result_key(row.model)
        if installed and row is source:
            # Installing a catalogue entry can assign it a new identity.
            replacement = installed[0]
        else:
            replacement = installed_by_key.get(row.key, installed_by_key.get(key))

        if replacement is not None:
            row.update_model(replacement)
            promoted.setdefault(_result_key(replacement), row)
        else:
            removed_model = removed_by_key.get(row.key, removed_by_key.get(key))
            if removed_model is not None:
                row.update_model(removed_model)
            remaining.append(row)

    return [promoted[key] for key in installed_by_key if key in promoted] + remaining


class PackageFilters(NamedTuple):
    name: str
    only_apps: bool
    only_installed: bool
    only_updates: bool
    only_verified: bool
    type: Optional[str]


class PackageSelection(NamedTuple):
    packages: List[PackageView]
    installed_only: bool
    show_update_checks: bool


def summarize_packages(packages: List[PackageView]) -> dict:
    info = new_pkgs_info()
    for package in packages:
        update_info(package, info)

    return info


def _matches_package(model: SoftwarePackage, filters: PackageFilters, name: str) -> bool:
    return ((not filters.only_installed or model.installed)
            and (not filters.only_apps or not model.installed or model.is_application())
            and (not filters.only_updates or (model.installed and model.update and not model.is_update_ignored()))
            and (not filters.only_verified or model.is_trustable())
            and (filters.type in (None, ALL_PACKAGE_TYPES) or model.get_type() == filters.type)
            and (not name or name in model.name.lower()))


def select_packages(packages: List[PackageView], filters: PackageFilters) -> PackageSelection:
    name = filters.name.strip().lower()
    matched = [row for row in packages if _matches_package(row.model, filters, name)]
    # Keep the inventory order or catalogue relevance unless the name filter sets its own ranking.
    if name:
        matched = sort_packages(matched, name)
    installed_only = all(row.model.installed for row in packages)
    show_update_checks = installed_only and any(row.model.update and not row.model.is_update_ignored()
                                                for row in matched)
    return PackageSelection(matched, installed_only, show_update_checks)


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
