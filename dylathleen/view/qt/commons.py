from typing import List, Dict, Any, Optional, TypeVar, Iterable

from dylathleen.api.abstract.model import SoftwarePackage
from dylathleen.view.qt.view_model import PackageView


def new_pkgs_info() -> Dict[str, Any]:
    return {'apps_count': 0,  # number of application packages
            'napps_count': 0,  # number of not application packages (libraries, runtimes or something else)
            'available_types': {},  # available package types in 'new_pkgs'
            'updates': 0,
            'app_updates': 0,
            'napp_updates': 0,
            'not_installed': 0,
            'installed': 0,
            'verified': 0}


def update_info(pkgv: PackageView, pkgs_info: Dict[str, Any]):
    pkgs_info['available_types'][pkgv.model.get_type()] = {'icon': pkgv.model.get_type_icon_path(), 'label': pkgv.get_type_label()}

    if pkgv.model.is_application():
        pkgs_info['apps_count'] += 1
    else:
        pkgs_info['napps_count'] += 1

    if pkgv.model.is_trustable():
        pkgs_info['verified'] += 1

    if pkgv.model.update and not pkgv.model.is_update_ignored():
        if pkgv.model.is_application():
            pkgs_info['app_updates'] += 1
        else:
            pkgs_info['napp_updates'] += 1

        pkgs_info['updates'] += 1

    if pkgv.model.installed:
        pkgs_info['installed'] += 1
    else:
        pkgs_info['not_installed'] += 1


Package = TypeVar('Package', SoftwarePackage, PackageView)


def _by_name(pkg: Package):
    return pkg.name.lower()


def sort_packages(pkgs: Iterable[Package], word: Optional[str], limit: int = 0) -> List[Package]:
    exact, starts_with, contains, others = [], [], [], []

    if not word:
        others.extend(pkgs)
    else:
        for p in pkgs:
            lower_name = p.name.lower()
            if word == lower_name:
                exact.append(p)
            elif lower_name.startswith(word):
                starts_with.append(p)
            elif word in lower_name:
                contains.append(p)
            else:
                others.append(p)

    res = []
    for app_list in (exact, starts_with, contains, others):
        if app_list:
            last = limit - len(res) if limit is not None and limit > 0 else None

            if last is not None and last <= 0:
                break

            to_add = app_list[0:last]
            to_add.sort(key=_by_name)
            res.extend(to_add)

    return res
