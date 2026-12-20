import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
try:
    from rail_studio import rail_ui as ui
    from PySide6.QtTest import QTest
except ModuleNotFoundError as e:
    if e.name!='PySide6':raise
    raise unittest.SkipTest('Qt optional')

class StudioTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=ui.QApplication.instance() or ui.QApplication([])
        cls.app.setStyle('Fusion')

    def setUp(self):
        profile=Path(self.enterContext(tempfile.TemporaryDirectory()))
        network=self.enterContext(patch("socket.create_connection",side_effect=AssertionError("offline only")))
        self.addCleanup(network.assert_not_called)
        self.w=ui.Studio(ui.Store(profile))
        self.w.setAttribute(ui.Qt.WA_DontShowOnScreen)
        self.w.show()
        self.app.processEvents()

    def tearDown(self):
        self.w.close()
        self.app.processEvents()

    def test_startup_and_planning_never_connect(self):
        w=self.w
        self.assertEqual(w.mode,'control')
        self.assertFalse(w.go.isEnabled())
        self.assertEqual(w.plan.task,ui.Task(200,10))
        w.select('profile')
        self.app.processEvents()
        self.assertAlmostEqual(w.task().peak,25,places=2)
        self.assertFalse(w.rows)
        self.assertFalse(w.report.isEnabled())
        self.assertFalse(w.go.isVisible())

    def test_reopen_motion_form_without_position_or_permission(self):
        w=self.w
        w.route.setCurrentIndex(2)
        w.strategy.setCurrentText(ui.MAPPED)
        w.dirgroup.button(1).click()
        w.time_unit.setCurrentText('分')
        w.units[0].setCurrentText('m')
        w.units[1].setCurrentText('m/s')
        w.inputs[1].setText('2')
        w.inputs[2].setText('0.1')
        w.inputs[3].setText('50')
        w.inputs[4].setText('0.08')
        w.curve_speed.setText('20')
        w.advanced.click()
        w.plan.mark_at(w.plan.wall_rail().point(.52))
        w.checked=time.monotonic()
        w.close()

        fresh=ui.Studio(w.store)
        self.addCleanup(fresh.close)
        self.assertEqual(fresh.task(),ui.Task(-12000,120,lead=.08,stop_by='time',
                                              curve_speed=20,map_zones=True))
        self.assertEqual((fresh.old_units,fresh.old_time),(('m','m/s'),'分'))
        self.assertTrue(fresh.advanced.isChecked())
        self.assertIsNone(fresh.plan.marker)
        self.assertIsNone(fresh.checked)
        self.assertFalse(fresh.go.isEnabled())
        self.assertFalse(fresh.rows)
        self.assertEqual(fresh.link_state,'尚未检查')

    def test_planning_does_not_replace_last_control_inputs(self):
        w=self.w
        w.pair.setCurrentIndex(0)
        w.inputs[0].setText('350')
        w.inputs[1].setText('7')
        w.refresh()
        w.select('profile')
        w.inputs[0].setText('700')
        w.refresh()
        w.close()

        fresh=ui.Studio(w.store)
        self.addCleanup(fresh.close)
        self.assertEqual(fresh.pair.currentIndex(),0)
        self.assertEqual(fresh.task(),ui.Task(350,7))

    def test_real_interlock(self):
        self.w.select('control')
        with patch.object(ui.QMessageBox,'warning',return_value=ui.QMessageBox.No) as dlg,patch.object(ui,'trial',side_effect=AssertionError):
            self.w.start()
            self.assertEqual(dlg.call_count,1)
            self.w.checked=time.monotonic()
            self.w.start()
            self.assertEqual(dlg.call_count,2)
            self.assertFalse(self.w.running)

    def test_overspeed_after_unit_change_blocks_preflight(self):
        w=self.w
        w.preset.setCurrentText('3000 mm / 1 s')
        w.load(w.preset.currentIndex())
        w.units[1].setCurrentText('m/s')
        self.assertEqual(w.task().hz,157479)
        w.inputs[2].setText('3.001')
        w.refresh()
        self.assertFalse(w.check_button.isEnabled())
        self.assertFalse(w.go.isEnabled())

    def test_slow_curve_preset_only_changes_speeds_and_invalidates_preflight(self):
        w=self.w
        w.route.setCurrentIndex(2)
        w.dirgroup.button(1).click()
        w.time_unit.setCurrentText('分')
        w.inputs[1].setText('2')
        w.units[1].setCurrentText('m/s')
        w.inputs[2].setText('3')
        w.curve_speed.setText('100')
        w.checked=time.monotonic()
        w.curve_preset.click()
        task=w.task()
        self.assertEqual((task.speed,task.curve_speed,task.sign,task.seconds),(40,10,-1,120))
        self.assertIsNone(w.checked)
        self.assertFalse(w.go.isEnabled())

    def test_drag_wall_platform_and_change_direction(self):
        w=self.w
        w.route.setCurrentIndex(1)
        self.app.processEvents()
        p=w.plan
        self.assertTrue(w.task().uses_selector)
        w.checked=time.monotonic()
        rail=p.wall_rail()
        task=w.task()
        QTest.mousePress(p,ui.Qt.LeftButton,pos=rail.point(.45).toPoint())
        self.assertNotIn('先到',p.marker_text.text())
        QTest.mouseMove(p,rail.point(.53).toPoint())
        QTest.mouseRelease(p,ui.Qt.LeftButton,pos=rail.point(.53).toPoint())
        self.assertIsNone(w.checked)
        self.assertTrue(ui.WallRail.on_straight(p.marker))
        self.assertFalse(ui.WallRail.on_straight((1,0)))
        self.assertFalse(ui.WallRail.on_straight((0,-.5)))
        self.assertIn('向左先到 S2 / X4',p.marker_text.text())
        self.assertEqual(w.task(),task)
        w.dirgroup.button(1).click()
        self.assertIn('向右先到 S3 / X3',p.marker_text.text())
        w.strategy.setCurrentText(ui.FOUR_ZONE)
        self.assertIn('S3 / X3（A 区）',p.marker_text.text())
        w.route.setCurrentIndex(0)
        self.assertIsNone(p.marker)

    def test_check_expires_in_dialog_and_on_diagnostics(self):
        w=self.w
        w.checked=time.monotonic()
        w.sync_actions()
        def expire(*args):
            w.checked-=121
            w.sync_actions()
            return ui.QMessageBox.Yes
        with patch.object(ui.QMessageBox,'warning',side_effect=expire),patch.object(ui,'trial') as trial:
            w.go.click()
            self.assertIsNone(w.checked)
            self.assertFalse(w.go.isEnabled())
            trial.assert_not_called()
        w.checked=time.monotonic()
        w.sync_actions()
        with patch.object(ui.DiagnosticDialog,'exec',return_value=0):
            w.diagnostic.click()
        self.assertIsNone(w.checked)
        self.assertFalse(w.go.isEnabled())
