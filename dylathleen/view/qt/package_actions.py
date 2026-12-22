"""Package operations shared by the table controls, the row menu and the inspector."""
from collections.abc import Callable, Iterable
from typing import NamedTuple

from PyQt5.QtGui import QIcon

from dylathleen.api.abstract.model import CustomSoftwareAction, SoftwarePackage
from dylathleen.api.abstract.view import MessageType
from dylathleen.api.progress import package_key
from dylathleen.commons import icon_cleanup
from dylathleen.commons.html import bold
from dylathleen.commons.icon_choices import icon_key
from dylathleen.view.qt.dialog import ConfirmationDialog
from dylathleen.view.qt.view_model import PackageView


def upgrade_build(package: SoftwarePackage, *, target: bool):
    """Match the exact build, including updates whose displayed version does not change."""
    if package.gem_name == 'snap':
        revision = getattr(package, 'target_revision' if target else 'rev', None)
        return (package.id, revision) if package.id and revision else None
    if package.gem_name == 'flatpak':
        # Match the inventory's display width after the backend has verified the transaction.
        commit = getattr(package, 'target_commit' if target else 'commit', None)
        return commit[:12] if commit else None
    if package.gem_name == 'appimage':
        # A direct URL can publish a different artifact under the same version.
        if target:
            candidate = getattr(package, 'update_candidate', None)
            artifact = getattr(candidate[2], 'id', None) if candidate else None
        else:
            artifact = (package.current_release or {}).get('artifact_id')
        if artifact:
            return 'artifact', artifact
    return package.latest_version if target else package.version


def select_upgrade_targets(packages: Iterable[PackageView], explicit_package: bool = False) -> tuple[SoftwarePackage, ...]:
    selected = (row.model for row in packages if row.model.can_be_updated()
                and not row.model.is_update_ignored() and (explicit_package or row.update_checked))
    return tuple({package_key(model): model for model in selected}.values())


def select_uninstall_targets(packages: Iterable[PackageView]) -> tuple[SoftwarePackage, ...]:
    selected = (row.model for row in packages if row.model.installed and row.model.is_application()
                and row.model.can_be_uninstalled())
    return tuple({package_key(model): model for model in selected}.values())


def package_cancel_label(package: SoftwarePackage, *, uninstall: bool = False) -> str | None:
    if package.gem_name == 'snap' or (not uninstall and package.gem_name in ('appimage', 'flatpak')):
        return 'operation.cancel'
    return None


def _bold(text: str) -> str:
    return '<span style="font-weight: bold">{}</span>'.format(text)


def _parag(text: str) -> str:
    return '<p>{}</p>'.format(text)


def request_uninstall(window, pkg: PackageView) -> None:
    from dylathleen.view.qt.upgrade_preview import cleanup_widgets

    i18n = window.i18n
    cleanup = icon_cleanup.plan(pkg.model)
    widgets = cleanup_widgets([(pkg.model.name, cleanup)], i18n) if cleanup else None
    if ConfirmationDialog(title=i18n['manage_window.apps_table.row.actions.uninstall.popup.title'],
                          body=_parag(i18n['manage_window.apps_table.row.actions.uninstall.popup.body'].format(
                              _bold(str(pkg)))),
                          widgets=widgets, min_width=480 if widgets else None, i18n=i18n).ask():
        if cleanup:
            window.begin_uninstall(pkg, cleanup)
        else:
            window.begin_uninstall(pkg)


def request_install(window, pkg: PackageView) -> None:
    i18n = window.i18n
    body = i18n['manage_window.apps_table.row.actions.install.popup.body'].format(_bold(str(pkg)))

    icon = MessageType.INFO
    if not pkg.model.is_trustable():
        warning = i18n['action.install.unverified.warning']
        icon = MessageType.WARNING
        body += '<br/><br/> {}'.format('<br/>'.join(('{}.'.format(phrase) for phrase in warning.split('.') if phrase)))

    if ConfirmationDialog(title=i18n['manage_window.apps_table.row.actions.install.popup.title'],
                          body=_parag(body), i18n=i18n, confirmation_icon_type=icon).ask():
        window.install(pkg)


def request_downgrade(window, pkg: PackageView) -> None:
    i18n = window.i18n
    if not pkg.model.requires_downgrade_confirmation() or ConfirmationDialog(
            title=i18n['manage_window.apps_table.row.actions.downgrade'],
            body=_parag(i18n['manage_window.apps_table.row.actions.downgrade.popup.body'].format(_bold(str(pkg)))),
            i18n=i18n).ask():
        window.begin_downgrade(pkg)


def request_custom_action(window, pkg: PackageView, action: CustomSoftwareAction) -> None:
    i18n = window.i18n
    if action.i18n_confirm_key:
        body = i18n[action.i18n_confirm_key].format(bold(pkg.model.name))
    else:
        body = '{} ?'.format(i18n[action.i18n_label_key])

    if not action.requires_confirmation or ConfirmationDialog(icon=QIcon(pkg.model.get_type_icon_path()),
                                                              title=i18n[action.i18n_label_key],
                                                              body=_parag(body),
                                                              i18n=i18n).ask():
        window.begin_execute_custom_action(pkg, action)


class PackageAction(NamedTuple):
    id: str
    label: str
    glyph: str
    run: Callable
    tooltip: str | None = None
    icon_path: str | None = None


def _backend_action(i18n, action: CustomSoftwareAction) -> PackageAction:
    return PackageAction(action.manager_method, i18n[action.i18n_label_key], 'wrench',
                         lambda window, pkg: request_custom_action(window, pkg, action),
                         i18n[action.i18n_description_key] if action.i18n_description_key else None,
                         action.icon_path)


def installation_action(pkg: PackageView, i18n) -> PackageAction | None:
    model = pkg.model
    if model.installed:
        if model.can_be_uninstalled():
            return PackageAction('uninstall', i18n['uninstall'].capitalize(), 'trash-2', request_uninstall,
                                 i18n['manage_window.bt_uninstall.tip'])
    elif model.can_be_installed():
        return PackageAction('install', i18n['install'].capitalize(), 'circle-plus', request_install,
                             i18n['manage_window.bt_install.tip'])
    elif action := model.alternative_install_action():
        return _backend_action(i18n, action)


def menu_actions(pkg: PackageView, i18n) -> Iterable[PackageAction]:
    """The row menu and working inspector share availability, order and callbacks."""
    model = pkg.model
    prefix = 'manage_window.apps_table.row.actions.'
    if model.installed:
        if model.can_be_updated() and not model.is_update_ignored():
            yield PackageAction('upgrade', i18n[prefix + 'upgrade'], 'circle-arrow-up',
                                lambda window, row: window.upgrade_package(row))
        if model.has_history():
            yield PackageAction('history', i18n[prefix + 'history'], 'history',
                                lambda window, row: window.begin_show_history(row))
        if model.can_be_downgraded():
            yield PackageAction('downgrade', i18n[prefix + 'downgrade'], 'circle-arrow-down', request_downgrade)
        if model.supports_ignored_updates():
            ignored = model.is_update_ignored()
            yield PackageAction('revert_ignore_updates' if ignored else 'ignore_updates',
                                i18n[prefix + ('ignore_updates_reverse' if ignored else 'ignore_updates')],
                                'bell' if ignored else 'bell-off', lambda window, row: window.begin_ignore_updates(row))
    for action in model.get_custom_actions() or ():
        yield _backend_action(i18n, action)
    if icon_key(model):
        yield PackageAction('change_icon', i18n['icons.change'], 'images',
                            lambda window, row: window.show_icon_picker(row))


def detail_actions(pkg: PackageView, i18n) -> Iterable[tuple[PackageAction, bool]]:
    """Table buttons stay in place when data is absent. The inspector omits inapplicable actions."""
    yield PackageAction('info', i18n['manage_window.apps_table.row.actions.info'], 'info',
                        lambda window, row: window.begin_show_info(row),
                        i18n['action.info.tooltip']), bool(pkg.model.has_info())
    if not pkg.model.installed:
        yield PackageAction('screenshots', i18n['inspector.screenshots'], 'images',
                            lambda window, row: window.begin_show_screenshots(row),
                            i18n['action.screenshots.tooltip']), bool(pkg.model.has_screenshots())


def inspector_actions(pkg: PackageView, i18n) -> list[PackageAction]:
    operations = list(menu_actions(pkg, i18n))
    installation = installation_action(pkg, i18n)
    primary = []
    if installation and not pkg.model.installed:
        primary.append(installation)
    elif operations and operations[0].id == 'upgrade':
        primary.append(operations.pop(0))
    if installation and pkg.model.installed:
        operations.append(installation)
    primary.extend(item for item, available in detail_actions(pkg, i18n) if available)
    return primary + operations
