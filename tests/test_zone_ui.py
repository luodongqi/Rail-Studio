import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

try:
    from rail_studio import rail_ui, zone_ui
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    raise unittest.SkipTest("Qt optional")

from rail_studio.calibration import NOMINAL, Store


class DialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = rail_ui.QApplication.instance() or rail_ui.QApplication([])
        cls.app.setStyle("Fusion")

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.network = self.enterContext(patch("socket.create_connection", side_effect=AssertionError))
        self.w = rail_ui.Studio(Store(self.root/"profile"))
        self.w.setAttribute(rail_ui.Qt.WA_DontShowOnScreen)
        self.w.show()
        self.d = zone_ui.SpeedDialog(self.w, NOMINAL)
        self.d.setAttribute(rail_ui.Qt.WA_DontShowOnScreen)
        self.d.show()
        self.app.processEvents()

    def tearDown(self):
        self.d.close()
        self.w.close()
        self.app.processEvents()
        self.network.assert_not_called()

    def test_main_dialog_invalidates_preflight(self):
        w = self.w
        w.select("control")
        w.checked = time.monotonic()
        with patch.object(rail_ui.SpeedDialog, "exec", return_value=0) as open_window:
            w.zone_button.trigger()
            self.assertIsNone(w.checked)
            open_window.assert_called_once()
            w.running = True
            w.open_speeds()
            open_window.assert_called_once()
            w.running = False

    def test_no_values_or_writes_before_read(self):
        self.assertIsNone(self.d.device.reading)
        self.assertFalse(self.d.apply.isEnabled())
        self.assertFalse(self.d.restore.isEnabled())
        self.assertTrue(self.d.read_live.isEnabled())
        self.assertTrue(all(label.text()=="—" for label in self.d.current))
