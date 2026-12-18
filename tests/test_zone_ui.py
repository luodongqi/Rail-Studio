"""Qt dialog checks. Both input sources use simulators and isolated storage."""
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

try:
    from PySide6.QtTest import QTest
    from rail_studio import rail_ui, zone_ui
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    raise unittest.SkipTest("Qt optional")

from rail_studio.calibration import NOMINAL, Store
from rail_studio.zone_settings import ZoneSettings
from tests.test_zone_settings import FakeDevice


class DialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = rail_ui.QApplication.instance() or rail_ui.QApplication([])
        cls.app.setStyle("Fusion")

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.sim = FakeDevice()
        self.network = self.enterContext(patch("socket.create_connection", side_effect=AssertionError))
        self.conn = self.enterContext(patch("rail_studio.zone_settings.connect", side_effect=self.sim.plc))
        self.enterContext(patch.object(zone_ui, "ZoneSettings", side_effect=lambda k, **kw:
                                      ZoneSettings(k, root=self.root, **kw)))
        self.w = rail_ui.Studio(Store(self.root/"profile"))
        self.w.setAttribute(rail_ui.Qt.WA_DontShowOnScreen)
        self.w.show()
        self.d = zone_ui.SpeedDialog(self.w, NOMINAL)
        self.d.setAttribute(rail_ui.Qt.WA_DontShowOnScreen)
        self.d.show()
        self.app.processEvents()

    def tearDown(self):
        self.wait()
        self.d.close()
        self.w.close()
        self.app.processEvents()
        self.network.assert_not_called()

    def wait(self):
        deadline = time.monotonic()+4
        while self.d.busy and time.monotonic() < deadline:
            QTest.qWait(15)
        self.assertFalse(self.d.busy)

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
        self.conn.assert_not_called()

    def test_offline_changes_stay_local(self):
        d = self.d
        d.preset.click()
        d.edits[0].setText("100")
        self.assertFalse(d.apply.isEnabled())
        d.edits[0].clear()
        d.apply.click()
        self.wait()
        self.assertEqual(d.device.reading.raw, (5249, 1050, 1050, 1050))
        d.restore.click()
        self.wait()
        self.assertEqual(d.device.reading.raw, (5249,)*4)
        self.conn.assert_not_called()
        self.assertFalse((self.root/"zone_settings").exists())

    def test_live_read_confirm_cancel_restore(self):
        d = self.d
        d.preset.click()
        d.read_live.click()
        self.assertFalse(d.apply.isEnabled())
        self.wait()
        self.assertTrue(all(not e.text() for e in d.edits))
        d.preset.click()
        with patch.object(zone_ui, "confirm", return_value=False) as question:
            d.apply.click()
            self.assertIn("5249 → 1050", question.call_args.args[-1])
        self.assertFalse(self.sim.writes)
        with patch.object(zone_ui, "confirm", return_value=True) as question:
            d.apply.click()
            self.assertFalse(d.read_live.isEnabled())
            self.assertFalse(d.restore.isEnabled())
            self.wait()
            self.assertTrue(d.restore.isEnabled(), d.status.text())
            d.restore.click()
            self.assertIn("超过调试范围", question.call_args.args[-1])
            self.wait()
        self.assertEqual(len(self.sim.writes), 8)
        self.assertFalse(d.restore.isEnabled())
        self.assertIsNone(self.sim.started)

    def test_blocked_read_cannot_write(self):
        d = self.d
        self.sim.x[2] = 1
        d.read_live.click()
        self.wait()
        self.assertIn("X2", d.status.text())
        self.assertFalse(d.apply.isEnabled())
        self.assertFalse(d.restore.isEnabled())
        self.sim.x[2] = 0
        d.read_live.click()
        self.wait()
        d.preset.click()
        self.sim.x[2] = 1
        with patch.object(zone_ui, "confirm", return_value=True):
            d.apply.click()
            self.wait()
        self.assertFalse(self.sim.writes)
        self.assertIn("X2", d.status.text())
        self.assertFalse(d.apply.isEnabled())

    def test_explicit_return_to_demo(self):
        d = self.d
        d.read_live.click()
        self.wait()
        d.offline.click()
        d.preset.click()
        d.apply.click()
        self.wait()
        self.assertFalse(d.device.live)
        self.assertFalse(self.sim.writes)
        self.conn.assert_called_once()
