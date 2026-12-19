from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from dylathleen.api.abstract.controller import InventoryState
from dylathleen.gems.debget.model import DebGetApplication
from dylathleen.gems.flatpak.model import FlatpakApplication
from dylathleen.gems.snap.model import SnapApplication
from dylathleen.view.qt.inspector import InventorySummary


class InventorySummaryTest(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        profile = patch('dylathleen.view.qt.inspector.get_profile')
        self.profile = profile.start().return_value
        self.addCleanup(profile.stop)
        self.profile.config_dir = Path(directory.name)

    def test_only_complete_checks_replace_the_snapshot(self):
        summary = InventorySummary()
        self.assertEqual(('AppImage', 'bin', 'debget', 'flatpak', 'snap'), summary.enabled)
        self.assertEqual('—', summary.count('any', 'updates'))
        result = dict(installed=[], states={FlatpakApplication: InventoryState.CHECKED,
                                            SnapApplication: InventoryState.CHECKED})
        summary.record(result)
        summary.counts = {'flatpak': dict(apps_count=4, updates=2), 'snap': dict(apps_count=1, updates=0)}
        summary.save_checked(result)
        restored = InventorySummary()
        restored.checking = True
        self.assertFalse(restored.states)
        self.assertFalse(restored.installed_models)
        self.assertEqual('5', restored.count('any', 'installed'))
        self.assertEqual('0', restored.count('snap', 'updates'))
        self.assertEqual('—', restored.count('bin', 'installed'))
        result['states'][FlatpakApplication] = InventoryState.FAILED
        restored.record(result)
        restored.counts = {'snap': dict(apps_count=3, updates=1)}
        restored.save_checked(result)
        self.assertFalse(restored.checking)
        self.assertTrue(restored.using_saved('flatpak'))
        self.assertEqual('3 ?', restored.count('any', 'updates'))
        self.assertEqual('3', restored.count('snap', 'installed'))
        self.assertEqual(summary.last_check, restored.last_check)
        self.assertEqual(summary.saved, InventorySummary().saved)
        self.profile.config_dir /= 'preview'
        self.assertIsNone(InventorySummary().last_check)

    def test_disabled_debget_counts_do_not_resurface_on_restart_or_reenable(self):
        manager = Mock()
        manager.get_enabled_types.return_value = {FlatpakApplication, DebGetApplication}
        summary = InventorySummary()
        summary.configure(manager)
        result = dict(installed=[], states={FlatpakApplication: InventoryState.CHECKED,
                                            DebGetApplication: InventoryState.CHECKED})
        summary.record(result)
        summary.counts = {'flatpak': dict(apps_count=3, updates=1), 'debget': dict(apps_count=7, updates=4)}
        summary.save_checked(result)
        restored = InventorySummary()
        restored.configure(manager)
        self.assertEqual('10', restored.count('any', 'installed'))
        manager.get_enabled_types.return_value = {FlatpakApplication}
        restored.configure(manager)
        self.assertEqual('3', restored.count('any', 'installed'))
        self.assertEqual('1', restored.count('any', 'updates'))
        again = InventorySummary()
        manager.get_enabled_types.return_value.add(DebGetApplication)
        again.configure(manager)
        self.assertNotIn('debget', again.saved)
        result['states'][DebGetApplication] = InventoryState.UNAVAILABLE
        again.record(result)
        self.assertEqual(InventoryState.UNAVAILABLE, again.states['debget'])
        self.assertEqual('—', again.count('debget', 'installed'))
        self.assertFalse(again.using_saved('debget'))
        manager.get_enabled_types.return_value.clear()
        again.configure(manager)
        self.assertIsNone(InventorySummary().last_check)
        self.assertEqual('—', again.count('any', 'updates'))

    def test_corrupt_or_incompatible_cache_is_ignored(self):
        for value in ('x', '[]', '{"checked":"2020-01-01","counts":{"bin":{"updates":-1}}}'):
            summary = InventorySummary()
            summary.settings.setValue(summary.KEY, value)
            self.assertIsNone(InventorySummary().last_check)
