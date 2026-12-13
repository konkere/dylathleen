"""Package operations shared by the table controls, the row menu and the inspector."""
from collections.abc import Iterable
from typing import NamedTuple, Optional

from PyQt5.QtGui import QIcon

from dylathleen.api.abstract.model import CustomSoftwareAction, SoftwarePackage
from dylathleen.api.abstract.view import MessageType
from dylathleen.api.progress import package_key
from dylathleen.commons.html import bold
from dylathleen.view.qt.dialog import ConfirmationDialog
from dylathleen.view.qt.view_model import PackageView


MAIN, AUXILIARY, REMOVAL = 'main', 'aux', 'remove'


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


def _bold(text: str) -> str:
    return '<span style="font-weight: bold">{}</span>'.format(text)


def _parag(text: str) -> str:
    return '<p>{}</p>'.format(text)


def request_uninstall(window, pkg: PackageView) -> None:
    i18n = window.i18n
    if ConfirmationDialog(title=i18n['manage_window.apps_table.row.actions.uninstall.popup.title'],
                          body=_parag(i18n['manage_window.apps_table.row.actions.uninstall.popup.body'].format(
                              _bold(str(pkg)))),
                          i18n=i18n).ask():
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


class InspectorAction(NamedTuple):
    """One operation the working inspector offers for the active package."""
    id: str
    label: str
    glyph: str = None  # a Lucide icon of the workspace
    tooltip: str = None
    enabled: bool = True
    group: str = AUXILIARY
    action: Optional[CustomSoftwareAction] = None  # a backend operation with its own icon

    @property
    def wide(self) -> bool:
        return self.group == REMOVAL


def _backend_operation(i18n, action: CustomSoftwareAction, group: str = AUXILIARY) -> InspectorAction:
    return InspectorAction(action.manager_method, i18n[action.i18n_label_key], None,
                           i18n[action.i18n_description_key] if action.i18n_description_key else None, True, group,
                           action)


def inspector_actions(pkg: PackageView, i18n) -> list[InspectorAction]:
    """Operations under the same applicability rules as the table controls and the row menu."""
    model = pkg.model
    installed = model.installed
    main, auxiliary = [], []

    if installed:
        if model.can_be_updated() and not model.is_update_ignored():
            main.append(InspectorAction('upgrade', i18n['manage_window.apps_table.row.actions.upgrade'],
                                        'circle-arrow-up', group=MAIN))
    elif model.can_be_installed():
        main.append(InspectorAction('install', i18n['install'].capitalize(), 'circle-plus',
                                    i18n['manage_window.bt_install.tip'], group=MAIN))
    elif action := model.alternative_install_action():
        main.append(_backend_operation(i18n, action, MAIN))

    main.append(InspectorAction('info', i18n['manage_window.apps_table.row.actions.info'], 'info',
                                i18n['action.info.tooltip'], bool(model.has_info()), MAIN))

    if installed:
        if model.has_history():
            auxiliary.append(InspectorAction('history', i18n['manage_window.apps_table.row.actions.history'], 'history'))
        if model.can_be_downgraded():
            auxiliary.append(InspectorAction('downgrade', i18n['manage_window.apps_table.row.actions.downgrade'],
                                             'circle-arrow-down'))
        if model.supports_ignored_updates():
            ignored = model.is_update_ignored()
            auxiliary.append(InspectorAction('revert_ignore_updates' if ignored else 'ignore_updates',
                                             i18n['manage_window.apps_table.row.actions.ignore_updates_reverse'
                                                  if ignored else 'manage_window.apps_table.row.actions.ignore_updates'],
                                             'bell' if ignored else 'bell-off'))
    else:
        auxiliary.append(InspectorAction('screenshots', i18n['inspector.screenshots'], 'images',
                                         i18n['action.screenshots.tooltip'], bool(model.has_screenshots())))

    auxiliary.extend(_backend_operation(i18n, action) for action in model.get_custom_actions() or ())
    if installed and model.can_be_uninstalled():
        auxiliary.append(InspectorAction('uninstall', i18n['uninstall'].capitalize(), 'trash-2',
                                         i18n['manage_window.bt_uninstall.tip'], group=REMOVAL))
    return main + auxiliary


def run_inspector_action(window, pkg: PackageView, item: InspectorAction) -> None:
    """Enter the operation through the same window path as the table controls and the row menu."""
    if item.action is not None:
        request_custom_action(window, pkg, item.action)
    elif item.id == 'upgrade':
        window.upgrade_package(pkg)
    elif item.id == 'install':
        request_install(window, pkg)
    elif item.id == 'uninstall':
        request_uninstall(window, pkg)
    elif item.id == 'downgrade':
        request_downgrade(window, pkg)
    elif item.id == 'history':
        window.begin_show_history(pkg)
    elif item.id == 'info':
        window.begin_show_info(pkg)
    elif item.id == 'screenshots':
        window.begin_show_screenshots(pkg)
    elif item.id in ('ignore_updates', 'revert_ignore_updates'):
        window.begin_ignore_updates(pkg)
