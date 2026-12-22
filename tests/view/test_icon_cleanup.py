import os
from collections import defaultdict
from copy import copy
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from PyQt5.QtWidgets import QCheckBox, QScrollArea

from dylathleen.api.abstract.controller import TransactionResult, UpgradeRequirement
from dylathleen.api.abstract.view import UpgradePreview
from dylathleen.api.exception import OperationOutcomeUnknown
from dylathleen.commons.icon_choices import IconChoices, icon_key
from dylathleen.commons.icon_cleanup import plan
from dylathleen.context import apply_style_sheet, set_theme
from dylathleen.daemon.client import UpgradeCancelled
from dylathleen.gems.appimage.model import AppImage
from dylathleen.gems.bin.model import BinApplication
from dylathleen.gems.debget.model import DebGetApplication
from dylathleen.gems.flatpak.model import FlatpakApplication
from dylathleen.gems.snap.model import SnapApplication
from dylathleen.view.qt.dialog import ConfirmationDialog
from dylathleen.view.qt.inspector import WrappedLabel
from dylathleen.view.qt.package_actions import request_uninstall
from dylathleen.view.qt.thread import UninstallPackage, UninstallSelected
from dylathleen.view.qt.upgrade_preview import UpgradeConfirmation, UpgradePreviewQt
from dylathleen.view.qt.workspace_style import WORKSPACE_PALETTES, apply_workspace_style
from dylathleen.view.util.translation import I18n, get_locale_keys
from tests.common.test_icon_choices import image
from tests.view.test_application_icons import IconWindowTest


class RemovalTest(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        env = patch.dict(os.environ, HOME=temp.name, XDG_DATA_HOME=temp.name + '/share',
                         XDG_CONFIG_HOME=temp.name + '/config', XDG_DATA_DIRS=temp.name + '/system')
        env.start()
        self.addCleanup(env.stop)
        self.store = IconChoices()
        self.tr = defaultdict(str)
        self.manager = Mock()
        self.manager.requires_root.return_value = False
        self.one = AppImage(name='Demo', installed=True, install_id='one', install_dir='/one')
        self.two = AppImage(name='Demo', installed=True, install_id='two', install_dir='/two')

    def save(self, pkg):
        return self.store.directory / self.store.save(icon_key(pkg), image(), 'theme', 'demo').filename

    def single(self, pkg, enabled=True):
        worker = UninstallPackage(self.manager, Mock(), self.tr, Mock(model=pkg))
        worker.cleanup = plan(pkg)
        worker.cleanup.enabled = enabled
        worker.request_confirmation = Mock(return_value=False)
        worker.notify_finished = Mock()
        worker.run()
        self.assertIsNone(worker.cleanup)
        return worker

    def test_confirmed_installation_only_across_backends(self):
        deb = DebGetApplication('demo', None, ('1', 'installed'), 'github', None, {})
        deb.architecture = 'amd64'
        entry = dict(url='https://github.com/user/tool/releases/tag/1')
        for pkg in (self.one, deb, BinApplication('/bin/tool', entry, False, self.tr),
                    SnapApplication(name='player', id='store', app=True, installed=True, rev='1'),
                    FlatpakApplication(id='org.demo.Player', installation='system', installed=True,
                                       arch='x86_64', branch='stable', origin='flathub')):
            with self.subTest(backend=pkg.get_type()):
                path = self.save(pkg)
                removed = copy(pkg)
                removed.installed = False
                self.manager.uninstall.return_value = TransactionResult(False, None, [removed])
                self.single(pkg, False)
                self.assertTrue(path.is_file())
                self.single(pkg)
                self.assertFalse(path.exists())
                self.assertIsNone(self.store.load(icon_key(pkg))[0])

    def test_batch_opt_out_preserves_both_choices(self):
        path = self.save(self.one)
        self.save(self.two)
        worker = UninstallSelected(self.manager, Mock(), self.tr)

        def confirm(**kwargs):
            plans = kwargs['components'][0].icon_cleanup
            self.assertEqual(2, len(plans))
            for _, item in plans:
                item.enabled = False
            return True

        worker.request_confirmation = confirm
        worker.targets = self.one, self.two
        self.manager.uninstall.side_effect = [TransactionResult(True, None, [pkg]) for pkg in worker.targets]
        worker.run()
        self.assertEqual(2, self.manager.uninstall.call_count)
        for pkg in (self.one, self.two):
            self.assertIsNotNone(self.store.load(icon_key(pkg))[0])
        self.assertTrue(path.exists())

    def test_no_confirmation_of_removal_or_reinstallation(self):
        path = self.save(self.one)
        for outcome in (TransactionResult.fail(), TransactionResult(True, None, [self.two]),
                        TransactionResult(True, [self.one], [self.one]), UpgradeCancelled(), OperationOutcomeUnknown()):
            self.manager.uninstall.side_effect = [outcome]
            self.single(self.one)
            self.assertTrue(path.exists())
            self.assertIsNotNone(self.store.load(icon_key(self.one))[0])

    def test_retry_does_not_repeat_package_operation(self):
        path = self.save(self.one)
        self.manager.uninstall.return_value = TransactionResult(True, None, [self.one])
        with (patch('dylathleen.commons.icon_cleanup._prune', side_effect=[OSError(), None]) as prune,
              patch.object(UninstallPackage, 'request_confirmation', return_value=True) as ask,
              self.assertLogs('dylathleen.commons.icon_cleanup', level='WARNING')):
            worker = UninstallPackage(self.manager, Mock(), self.tr, Mock(model=self.one))
            worker.cleanup = plan(self.one)
            worker.run()
        self.manager.uninstall.assert_called_once()
        self.assertEqual(2, prune.call_count)
        self.assertIn(path.name[:12], ask.call_args.kwargs['body'].replace('&#8203;', ''))

    def test_cancel_before_and_during_batch_keeps_unconfirmed_and_shared_resources(self):
        path = self.save(self.one)
        self.save(self.two)
        worker = UninstallSelected(self.manager, Mock(), self.tr)
        worker.notify_finished = Mock()
        worker.request_confirmation = Mock(side_effect=[False, True])
        worker.targets = self.one, self.two
        worker.run()
        self.manager.uninstall.assert_not_called()
        self.assertTrue(path.exists())
        self.assertIsNotNone(self.store.load(icon_key(self.one))[0])
        worker.targets = self.one, self.two
        self.manager.uninstall.side_effect = [TransactionResult(True, None, [self.one]), UpgradeCancelled()]
        worker.run()
        self.assertTrue(worker.notify_finished.call_args.args[0]['cancelled'])
        self.assertIsNone(self.store.load(icon_key(self.one))[0])
        self.assertIsNotNone(self.store.load(icon_key(self.two))[0])
        self.assertTrue(path.exists())


class CleanupDialogTest(IconWindowTest):
    def setUp(self):
        super().setUp()
        self.pkg = self.row()
        self.icons.choices.save(icon_key(self.pkg.model), image(), 'theme', 'demo')

    def test_single_opt_out_and_cancel(self):
        def answer(dialog):
            box = dialog.findChild(QCheckBox, 'icon_cleanup')
            self.assertTrue(box.isChecked())
            box.click()
            return accepted

        with (patch.object(ConfirmationDialog, 'ask', answer),
              patch.object(self.window, 'begin_uninstall') as begin):
            accepted = False
            request_uninstall(self.window, self.pkg)
            begin.assert_not_called()
            accepted = True
            request_uninstall(self.window, self.pkg)
            self.assertFalse(begin.call_args.args[1].enabled)

    def test_batch_toggle_and_personal_icon_checks_during_removal(self):
        pkg = self.pkg.model
        choice = plan(pkg)
        tr = self.window.i18n
        preview = UpgradePreview([UpgradeRequirement(pkg)], removing=True, icon_cleanup=[(pkg.name, choice)])
        page = UpgradeConfirmation(dict(title='Test', confirmation_label=None, deny_label=None), '',
                                   [UpgradePreviewQt(preview, tr)], tr)
        page.resize(660, 440)
        page.show()
        self.addCleanup(page.close)
        self.qt.processEvents()
        box = page.findChild(QCheckBox, 'icon_cleanup')
        self.assertTrue(box.isChecked())
        box.click()
        self.assertFalse(choice.enabled)
        self.assertEqual(0, page.findChild(QScrollArea).horizontalScrollBar().maximum())
        self.icons.removing(True)
        with patch('dylathleen.commons.window_icons.sync') as sync:
            self.icons.inventory([self.pkg])
            self.finish_choices()
            sync.assert_not_called()
        self.icons.removing(False, [pkg])
        self.assertNotIn(choice.key, self.icons._installed)

    def test_single_dialog_fits_translations_and_themes(self):
        self.addCleanup(self.qt.setPalette, self.qt.palette())
        self.addCleanup(apply_style_sheet, self.qt, self.qt.styleSheet())

        def check(dialog):
            dialog.show()
            try:
                self.qt.processEvents()
                scroll = dialog.findChild(QScrollArea)
                self.assertEqual(0, scroll.horizontalScrollBar().maximum())
                self.assertEqual(0, scroll.verticalScrollBar().maximum())
                for label in dialog.findChildren(WrappedLabel):
                    self.assertGreaterEqual(label.height(), label.heightForWidth(label.width()), label.text())
            finally:
                dialog.close()

        with patch.object(ConfirmationDialog, 'ask', check):
            for theme in WORKSPACE_PALETTES:
                set_theme(theme, self.qt, self.window.logger)
                apply_workspace_style(self.window, theme)
                for language in ('ca', 'de', 'en', 'es', 'fr', 'it', 'pt', 'ru', 'tr', 'zh'):
                    with self.subTest(theme=theme, language=language):
                        self.window.i18n = I18n(*get_locale_keys(language), *get_locale_keys('en'))
                        request_uninstall(self.window, self.pkg)
