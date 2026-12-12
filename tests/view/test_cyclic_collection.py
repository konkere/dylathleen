import gc
from logging import getLogger
from unittest.mock import Mock, patch
from weakref import ref

from PyQt5.QtCore import QEvent
from PyQt5.QtWidgets import QApplication, QVBoxLayout, QWidget

from dylathleen.context import apply_style_sheet, set_theme
from dylathleen.view.qt.qt_utils import fit_dialog, no_cyclic_collection
from tests.qt import QtTestCase, restore_style_sheet


class ProbeWidget(QWidget):
    """Reports the collector state whenever Qt calls back into Python while polishing this widget."""

    def __init__(self, abandoned: ref):
        super().__init__()
        self.abandoned = abandoned
        self.collecting = []
        self.released = []
        self.setLayout(QVBoxLayout())

    def event(self, event: QEvent) -> bool:
        self.collecting.append(gc.isenabled())
        self.released.append(self.abandoned() is None)
        return super().event(event)


def closed_window_in_a_cycle() -> ref:
    """Build a closed window that only the cyclic garbage collector can release."""
    window = QWidget()
    window.setObjectName('abandoned_window')
    window.attachment = {'window': window}
    window.close()
    return ref(window)


class CyclicCollectionTest(QtTestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication(['test', '-platform', 'offscreen'])

    def setUp(self):
        self.addCleanup(gc.enable if gc.isenabled() else gc.disable)
        gc.enable()
        self.addCleanup(restore_style_sheet, self.qt, self.qt.styleSheet())
        # Repolish events reach a widget only while a style sheet is active.
        set_theme('light', self.qt, getLogger(__name__))

    def probe(self, polished: bool = True) -> ProbeWidget:
        widget = ProbeWidget(closed_window_in_a_cycle())
        self.addCleanup(widget.deleteLater)
        if polished:
            # Qt reports the repolish of a widget only once it has been polished for the first time.
            widget.ensurePolished()
        return widget

    def test_nested_walk_cannot_collect_a_window_even_when_it_raises(self):
        starts = []

        def observe(phase, info):
            if phase == 'start':
                starts.append(info['generation'])

        with no_cyclic_collection():
            abandoned = closed_window_in_a_cycle()
            gc.callbacks.append(observe)
            try:
                with self.assertRaises(RuntimeError):
                    with no_cyclic_collection():
                        raise RuntimeError('nested walk failed')
                self.assertFalse(gc.isenabled())
                self.assertIsNotNone(abandoned())
                self.assertEqual([], starts)
            finally:
                gc.callbacks.remove(observe)
        self.assertTrue(gc.isenabled())
        gc.collect()
        self.assertIsNone(abandoned())

    def test_no_cyclic_collection_respects_a_disabled_collector(self):
        gc.disable()
        abandoned = closed_window_in_a_cycle()
        with no_cyclic_collection():
            self.assertFalse(gc.isenabled())
        self.assertFalse(gc.isenabled())
        self.assertIsNotNone(abandoned())

    def test_reentry_during_preliminary_collection(self):
        collect = gc.collect
        states = []

        def reenter():
            states.append(gc.isenabled())
            if len(states) == 1:
                with no_cyclic_collection():
                    states.append(gc.isenabled())
            return collect()

        with patch.object(gc, 'collect', side_effect=reenter):
            with no_cyclic_collection():
                self.assertFalse(gc.isenabled())
        self.assertEqual([False, False], states)
        self.assertTrue(gc.isenabled())

    def test_style_change_can_reenter_dialog_fitting(self):
        states = []
        dialog = self.probe(polished=False)

        class ReentrantWidget(QWidget):
            def changeEvent(self, event):
                super().changeEvent(event)
                if event.type() == QEvent.StyleChange and not states:
                    states.append(gc.isenabled())
                    fit_dialog(dialog)
                    states.append(gc.isenabled())

        widget = ReentrantWidget()
        self.addCleanup(widget.deleteLater)
        widget.ensurePolished()
        states.clear()
        with patch.object(gc, 'collect', wraps=gc.collect) as collect:
            apply_style_sheet(self.qt, 'QWidget { color: #202020; }')
        self.assertEqual([False, False], states)
        collect.assert_called_once_with()
        self.assertTrue(gc.isenabled())

    def test_no_cyclic_collection_releases_the_collector_when_the_walk_fails(self):
        widget = self.probe()
        widget.setStyleSheet = Mock(side_effect=RuntimeError('style sheet rejected'))
        with self.assertRaises(RuntimeError):
            apply_style_sheet(widget, 'QWidget { color: #101010; }')
        self.assertTrue(gc.isenabled())

    def test_theme_is_applied_without_the_collector_running(self):
        with patch.object(gc, 'disable', wraps=gc.disable) as disable:
            set_theme('knight', self.qt, getLogger(__name__))
        disable.assert_called_once_with()
        self.assertTrue(gc.isenabled())

    def test_widgets_are_not_collected_while_qt_walks_them(self):
        walks = {
            'style sheet': (True, lambda probe: apply_style_sheet(self.qt, 'QWidget { color: #101010; }')),
            'theme': (True, lambda probe: set_theme('knight', self.qt, getLogger(__name__))),
            'dialog fit': (False, fit_dialog),
        }
        for name, (polished, walk) in walks.items():
            with self.subTest(walk=name):
                probe = self.probe(polished)
                probe.collecting.clear()
                probe.released.clear()
                walk(probe)
                self.assertTrue(gc.isenabled())
                self.assertTrue(probe.collecting, 'Qt did not call back into Python')
                self.assertEqual([False], sorted(set(probe.collecting)), 'the collector ran during the walk')
                self.assertEqual([True], sorted(set(probe.released)), 'garbage survived until the walk')
