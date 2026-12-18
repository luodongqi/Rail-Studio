import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
try:
    from rail_studio import rail_ui as ui
except ModuleNotFoundError as e:
    if e.name!='PySide6':raise
    raise unittest.SkipTest('Qt optional')

class StudioTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=ui.QApplication.instance() or ui.QApplication([])
        cls.app.setStyle('Fusion')

    def setUp(self):
        profile=tempfile.TemporaryDirectory()
        self.addCleanup(profile.cleanup)
        self.w=ui.Studio(ui.Store(profile.name))
        self.w.setAttribute(ui.Qt.WA_DontShowOnScreen)
        self.w.show()
        self.app.processEvents()

    def tearDown(self):
        self.w.close()
        self.app.processEvents()

    def test_offline(self):
        w=self.w
        self.assertTrue(w.preview)
        self.assertEqual(len(w.rows),221)
        self.assertEqual(w.metrics[2].text(),'10.00')
        w.cursor=.5
        for m in ui.MODES.values():
            w.nav[m].click()
            self.app.processEvents()
            self.assertEqual(w.mode,m)
            self.assertFalse(w.grab().isNull())
            self.assertFalse(w.running)

    def test_params(self):
        w=self.w
        w.units[0].setCurrentText('m')
        self.assertAlmostEqual(float(w.inputs[0].text()),.5)
        w.dirgroup.button(1).click()
        self.assertLess(w.task().distance,0)
        w.inputs[0].setText('50')
        w.refresh()
        self.assertFalse(w.go.isEnabled())
        self.assertFalse(w.rows)
        w.select('control')
        self.assertFalse(w.go.isEnabled())

    def test_real_interlock(self):
        self.w.select('control')
        with patch.object(ui.QMessageBox,'warning',return_value=ui.QMessageBox.No) as dlg,patch.object(ui,'trial',side_effect=AssertionError):
            self.w.start()
            self.assertEqual(dlg.call_count,1)
            self.w.checked=time.monotonic()
            self.w.start()
            self.assertEqual(dlg.call_count,2)
            self.assertFalse(self.w.running)

    def test_task(self):
        w=self.w
        with tempfile.TemporaryDirectory() as tmp:
            original=ui.trial
            with patch.object(ui,'trial',side_effect=lambda *args:original(*args,root=Path(tmp),pace=0)):
                for mode in ('simulation','profile'):
                    w.select(mode)
                    w.start()
                    timeout=time.monotonic()+4
                    while w.running and time.monotonic()<timeout:
                        self.app.processEvents()
                        time.sleep(.01)
                    self.assertFalse(w.running)
                    self.assertTrue(w.export.isEnabled())
                    self.assertTrue(w.report.isEnabled())
                    self.assertTrue((w.folder/'index.html').exists())
