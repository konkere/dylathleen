from time import monotonic
from unittest.mock import patch

from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QCheckBox, QPushButton

from dylathleen.api.abstract.controller import UpgradeRequirement
from dylathleen.view.core.controller import GenericUpgradeRequirements
from dylathleen.gems.flatpak.model import FlatpakApplication
from dylathleen.view.qt.upgrade_preview import UpgradePreviewQt
from tests.view.package_window import PackageWindowTest


class UpgradeConfirmationTest(PackageWindowTest):
    def test_worker_waits_for_inline_decision_and_preserves_the_page(self):
        w = self.window
        self.full_view()
        w.display_limit = 40
        self.refresh_installed([FlatpakApplication(id=str(i), name=f'Example {i:03}', installed=True,
                                                   update=True, version='1', latest_version='2', installation='user')
                                for i in range(90)])
        self.filter_name('Example')
        w._change_page(1)
        table = w.table_apps
        table.setCurrentIndex(table.model().index(14, 0))
        w.pkgs[0].update_checked = False

        def state():
            return (w.page_index, w.input_name.text(), table.currentIndex(), table.verticalScrollBar().value(),
                    tuple(p.update_checked for p in w.matched_packages))

        worker = w.thread_update
        for mode, decision in (('full', 'cancel'), ('normal', 'close'), ('compact', 'accept')):
            w.view_actions[mode].trigger()
            QTest.qWait(30)
            table.verticalScrollBar().setValue(table.verticalScrollBar().maximum())
            before = state()
            single = decision == 'accept'
            targets = [w.pkgs[1]] if single else [p for p in w.matched_packages if p.update_checked]
            plan = GenericUpgradeRequirements([], [], [UpgradeRequirement(p.model) for p in targets], [], {})
            with self.subTest(mode=mode), patch.object(worker.internet_checker, 'is_available', return_value=True), \
                    patch.object(w.manager, 'get_upgrade_requirements', return_value=plan), \
                    patch.object(w.manager, 'system_upgrade_targets', return_value={}), \
                    patch.object(w.manager, 'requires_root', return_value=False), \
                    patch.object(w.manager, 'upgrade', return_value=True) as upgrade, \
                    patch.object(worker, '_write_summary_log'), patch.object(w, '_write_operation_logs'), \
                    patch.object(w, '_can_notify_user', return_value=False):
                if single:
                    w.upgrade_package(targets[0])
                else:
                    w.upgrade_selected()
                deadline = monotonic() + 3
                while w._upgrade_confirmation is None and monotonic() < deadline:
                    QTest.qWait(10)
                page = w._upgrade_confirmation
                self.assertIsNotNone(page)
                self.assertIs(page.window(), w)
                self.assertFalse(table.isVisible())
                self.assertFalse(w.pager.isEnabled())
                self.assertFalse(w.inspector.isEnabled())
                self.assertFalse(w.bt_upgrade.isVisible() and w.bt_upgrade.isEnabled())
                upgrade.assert_not_called()
                preview = page.findChild(UpgradePreviewQt)
                if single:
                    self.assertIsNone(preview.findChild(QCheckBox, 'upgrade_details_toggle'))
                    page.findChild(QPushButton, 'ok').click()
                else:
                    preview.findChild(QCheckBox, 'upgrade_details_toggle').click()
                    QTest.qWait(20)
                    self.assertEqual(len(targets), preview.details.layout().count())
                    if decision == 'close':
                        w.close()
                    else:
                        page.findChild(QPushButton, 'bt_cancel').click()
                self.assertTrue(table.isVisible())
                self.wait_for_action()
                if single:
                    upgrade.assert_called_once_with(plan, None, worker)
                else:
                    upgrade.assert_not_called()
                self.assertEqual(before, state())
