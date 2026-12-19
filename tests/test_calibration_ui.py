"""Check manual calibration and local settings without connecting to the PLC."""
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

try:
    from rail_studio import rail_ui as ui
    from rail_studio import calibration_ui as wizard
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    raise unittest.SkipTest("Qt optional")

from rail_studio import console_rail as classic
from rail_studio.calibration import NOMINAL, MANUAL, Store


class WizardTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = ui.QApplication.instance() or ui.QApplication([])
        cls.app.setStyle("Fusion")

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Store(self.root/"profile")
        self.network = self.enterContext(patch("socket.create_connection", side_effect=AssertionError("offline tests")))
        self.w = ui.Studio(self.store)
        self.w.setAttribute(ui.Qt.WA_DontShowOnScreen)
        self.w.show()
        self.d = wizard.CalibrationDialog(self.w, self.store, NOMINAL)
        self.d.setAttribute(ui.Qt.WA_DontShowOnScreen)
        self.d.show()
        self.app.processEvents()

    def tearDown(self):
        with patch.object(wizard, "confirm", return_value=True):
            self.d.close()
            self.w.close()
        self.app.processEvents()
        self.network.assert_not_called()

    def enter(self, end=5000, first=200, last=300):
        d = self.d
        d.first.setText(str(first))
        d.last.setText(str(last))
        d.start.setText("0")
        d.end.setText(str(end))
        d.attest.setChecked(True)
        d.add.click()

    def test_real_measurements_save_reload_reset_and_history(self):
        d = self.d
        d.source.setCurrentText(MANUAL)
        self.enter()
        d.next.click()
        d.direction.setCurrentIndex(1)
        d.distance.setText("150")
        d.unit.setCurrentText("cm")
        self.enter(-7500, 50, 35)
        self.assertEqual(d.samples[-1].mm, -150)
        d.next.click()
        with patch.object(wizard, "confirm", return_value=False):
            d.next.click()
        self.assertFalse(self.store.settings.exists())
        with patch.object(wizard, "confirm", return_value=True):
            d.next.click()
        self.assertEqual(self.store.load().k, 50)
        fresh = ui.Studio(Store(self.store.root))
        self.addCleanup(fresh.close)
        self.assertEqual(fresh.task().k, 50)
        fresh.checked = time.monotonic()
        with patch.object(ui, "confirm", return_value=True):
            fresh.defaults.trigger()
        self.assertIsNone(fresh.checked)
        self.assertEqual(self.store.load().k, NOMINAL)
        self.assertEqual(fresh.task().k, NOMINAL)
        history = wizard.HistoryDialog(fresh, self.store)
        with patch.object(wizard, "confirm", return_value=True):
            history.restore.click()
        self.assertEqual(self.store.load().k, 50)
        root = classic.tk.Tk()
        root.withdraw()
        try:
            window = classic.Window(root, self.store)
            root.after_cancel(window.poll_id)
            self.assertEqual(window.form.task().k, 50)
            with patch.object(classic.messagebox, "askyesno", return_value=True):
                window.reset_calibration()
            self.assertEqual(self.store.load().k, NOMINAL)
        finally:
            root.destroy()

    def test_invalid_data_undo_and_refit(self):
        d = self.d
        d.source.setCurrentText(MANUAL)
        self.enter(5000, 200, 100)
        self.assertFalse(d.samples)
        d.axis.setCurrentIndex(1)
        self.enter(5000, 200, 100)
        d.next.click()
        d.distance.setText("100")
        d.tol.setText("0.5")
        self.enter(5000, 200, 99)
        self.assertFalse(d.next.isEnabled())
        d.undo.click()
        self.assertEqual(len(d.samples), 1)
        d.tol.setText("1")
        self.enter(5000, 200, 100)
        self.assertTrue(d.next.isEnabled())
        with patch.object(wizard, "confirm", return_value=True):
            d.back.click()
        self.assertFalse(self.store.settings.exists())

    def test_corrupt_config_blocks_real_motion(self):
        self.store.root.mkdir()
        self.store.settings.write_text("{", encoding="utf8")
        self.w.reload_calibration()
        self.w.select("control")
        self.w.checked = time.monotonic()
        with patch.object(ui.QMessageBox, "warning", return_value=ui.QMessageBox.Yes), \
             patch.object(ui, "trial", side_effect=AssertionError):
            self.w.start()
        self.assertFalse(self.w.running)
        self.assertTrue(self.w.active.warning)
