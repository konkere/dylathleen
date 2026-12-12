import gc
from unittest import TestCase

from PyQt5.QtCore import QCoreApplication
from PyQt5.QtWidgets import QApplication

from dylathleen.context import apply_style_sheet


def restore_style_sheet(app: QCoreApplication, style_sheet: str):
    """Undo a theme change the same way set_theme applies one."""
    apply_style_sheet(app, style_sheet)


class QtTestCase(TestCase):
    """Releases the widgets a test leaves behind before the next test starts.

    A closed window survives in reference cycles until the cyclic garbage collector runs. Collect while no Qt call
    is on the stack instead of letting the collector delete the window inside a later Qt call.
    """

    def run(self, result=None):
        super().run(result)
        if QApplication.instance() is not None:
            gc.collect()
