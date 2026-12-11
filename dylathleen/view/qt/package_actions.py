from collections.abc import Iterable

from dylathleen.api.abstract.model import SoftwarePackage
from dylathleen.api.progress import package_key
from dylathleen.view.qt.view_model import PackageView


def select_upgrade_targets(packages: Iterable[PackageView], explicit_package: bool = False) -> tuple[SoftwarePackage, ...]:
    selected = (row.model for row in packages if row.model.can_be_updated()
                and not row.model.is_update_ignored() and (explicit_package or row.update_checked))
    return tuple({package_key(model): model for model in selected}.values())


def package_cancel_label(package: SoftwarePackage, *, uninstall: bool = False) -> str | None:
    if package.gem_name == 'snap':
        return 'operation.stop_observing'
    if not uninstall and package.gem_name in ('appimage', 'flatpak'):
        return 'cancel'
    return None
