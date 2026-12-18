import tempfile
import time
import unittest
from functools import partial
from pathlib import Path
from unittest.mock import patch
from rail_studio import console_rail
from rail_studio.es3_sim import Simulator
from rail_studio.plc_link import LinkError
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
        self.root=profile/"runs"
        self.enterContext(patch.object(ui,'trial',partial(console_rail.trial,root=self.root,pace=0)))
        self.w=ui.Studio(ui.Store(profile))
        self.w.setAttribute(ui.Qt.WA_DontShowOnScreen)
        self.w.show()
        self.app.processEvents()

    def tearDown(self):
        self.w.close()
        self.app.processEvents()

    def test_startup_and_offline_reports(self):
        w=self.w
        self.assertEqual(w.mode,'control')
        self.assertFalse(w.go.isEnabled())
        self.assertEqual(w.plan.task,ui.Task(200,10))
        for mode in ('simulation','profile'):
            w.offline_actions[mode].trigger()
            w.start()
            self.wait()
            self.assertTrue(w.export.isEnabled())
            self.assertTrue(w.report.isEnabled())
            self.assertTrue((w.folder/'index.html').is_file())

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

    def wait(self):
        deadline=time.monotonic()+6
        while self.w.running and time.monotonic()<deadline:
            self.app.processEvents()
            time.sleep(.01)
        self.assertFalse(self.w.running)

    def test_one_page_check_then_one_confirmed_segment(self):
        w=self.w
        dev=Simulator()
        dev.close=lambda:None
        w.dirgroup.button(1).click()
        with patch.object(console_rail,'connect',side_effect=dev.plc), \
             patch.object(ui.QMessageBox,'warning',return_value=ui.QMessageBox.Yes) as question:
            w.check_button.click()
            self.assertFalse(w.go.isEnabled())
            self.assertFalse(w.diagnostic.isEnabled())
            self.wait()
            self.assertTrue(w.go.isEnabled())
            self.assertFalse(dev.writes)
            w.go.click()
            self.assertFalse(w.calibrate.isEnabled())
            self.assertTrue(w.halt.isEnabled())
            self.wait()
            question.assert_called_once()
            self.assertEqual(question.call_args.args[-1],ui.QMessageBox.No)
            self.assertIn('反向',question.call_args.args[2])
            self.assertEqual(dev.writes.count(('M11',1)),1)
            self.assertIn('已确认静止',w.message.text())
            self.assertIsNone(w.checked)
            self.assertFalse(w.go.isEnabled())
            self.assertFalse(w.halt.isEnabled())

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
        rail=p.wall_rail()
        task=w.task()
        QTest.mousePress(p,ui.Qt.LeftButton,pos=rail.point(.45).toPoint())
        self.assertNotIn('先到',p.marker_text.text())
        QTest.mouseMove(p,rail.point(.53).toPoint())
        QTest.mouseRelease(p,ui.Qt.LeftButton,pos=rail.point(.53).toPoint())
        self.assertIn('向左先到 S2 / X4',p.marker_text.text())
        self.assertEqual(w.task(),task)
        w.dirgroup.button(1).click()
        self.assertIn('向右先到 S3 / X3',p.marker_text.text())
        w.strategy.setCurrentText(ui.FOUR_ZONE)
        self.assertIn('S3 / X3（A 区）',p.marker_text.text())
        w.route.setCurrentIndex(0)
        self.assertIsNone(p.marker)

    def test_default_ring_maps_four_zones_without_selector(self):
        from tests.test_mapped import Device
        w=self.w
        w.route.setCurrentIndex(2)
        self.assertTrue(w.map_zones)
        self.assertEqual(w.strategy.findText(ui.SELECTOR),-1)
        w.inputs[1].setText('10')
        w.units[1].setCurrentText('m/s')
        w.inputs[2].setText('3')
        w.curve_speed.setText('100')
        dev=Device()
        with patch.object(console_rail,'connect',side_effect=dev.plc):
            w.check_button.click()
            self.wait()
            self.assertTrue(w.go.isEnabled(),w.message.text())
            self.assertFalse(dev.writes)
            w.curve_speed.setText('101')
            self.assertFalse(w.go.isEnabled())
            w.curve_speed.setText('100')
            w.check_button.click()
            self.wait()
            checked,task=w.checked,w.task()
            QTest.mouseClick(w.plan,ui.Qt.LeftButton,pos=w.plan.wall_rail().point(.8).toPoint())
            self.assertEqual((w.checked,w.task()),(checked,task))
            self.assertTrue(w.go.isEnabled())
            with patch.object(ui.QMessageBox,'warning',return_value=ui.QMessageBox.No) as ask:
                w.go.click()
                self.assertIsNotNone(w.plan.marker)
                prompt=ask.call_args.args[2]
                self.assertEqual(prompt.count('157,479'),3)
                self.assertIn('5,249',prompt)
                self.assertIn('D512',prompt)
                self.assertFalse(dev.writes)
            with patch.object(ui.QMessageBox,'warning',return_value=ui.QMessageBox.Yes):
                w.go.click()
                self.assertIsNone(w.plan.marker)
                self.wait()
            self.assertIn('四区与方向已恢复',w.message.text())
            self.assertEqual(dev.writes.count(('M11',1)),1)

    def test_four_zone_preflight_and_restore(self):
        w=self.w
        w.route.setCurrentIndex(2)
        w.checked=time.monotonic()
        w.advanced.click()
        w.strategy.setCurrentText(ui.FOUR_ZONE)
        self.assertIsNone(w.checked)
        w.inputs[1].setText("5")
        w.refresh()
        dev=Simulator()
        dev.ring=True
        dev.close=lambda:None
        dev.d.update({502:600,504:2100,510:800,512:1050})
        with patch.object(console_rail,'connect',side_effect=dev.plc), \
             patch.object(ui.QMessageBox,'warning',return_value=ui.QMessageBox.Yes) as confirm:
            w.check_button.click()
            self.wait()
            self.assertTrue(w.go.isEnabled(),w.message.text())
            self.assertFalse(dev.writes)
            w.go.click()
            self.wait()
            self.assertIn('2100 → 1050',confirm.call_args.args[2])
            self.assertIn('D504 已恢复',w.message.text())
            self.assertEqual([(k,v) for k,v in dev.writes if k.startswith("D")],[('D504',1050),('D504',2100)])
            self.assertEqual(dev.writes.count(("M11",1)),1)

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

    def test_failed_check_disables_motion_and_preserves_last_response(self):
        w=self.w
        dev=Simulator()
        dev.close=lambda:None
        dev.x[2]=1
        with patch.object(console_rail,'connect',side_effect=[dev.plc()]+[LinkError("连接超时","测试")]*4), \
             patch.object(w.stop,"wait",return_value=False):
            w.check_button.click()
            self.wait()
            self.assertIn("X2 急停", w.message.text())
            self.assertFalse(w.go.isEnabled())
            last=w.read_info.text()
            w.check_button.click()
            self.wait()
            self.assertIn("连接超时",w.link.text())
            self.assertEqual(w.read_info.text(),last)
            self.assertIn("预检未通过",w.message.text())
            self.assertFalse(w.go.isEnabled())
            self.assertFalse(dev.writes)

    def test_diagnostic_summary_keeps_transient_failure_visible(self):
        dialog=ui.DiagnosticDialog(self.w)
        self.addCleanup(dialog.close)
        def probe(stop,notify):
            stamp="2026-01-01T00:00:00.000"
            notify(dict(time=stamp,status="读取超时",error="D100 读取超时"))
            notify(dict(time=stamp,status="超限",read_ms=229.,slow_read="D502",slow_ms=218.,error=""))
            notify(dict(time=stamp,status="正常",read_ms=17.,slow_read="D100",slow_ms=2.,error=""))
            return self.root/"diagnostic_test.csv"
        with patch("rail_studio.diagnostic_ui.diagnose",side_effect=probe) as test:
            dialog.run_button.click()
            deadline=time.monotonic()+3
            while dialog.busy and time.monotonic()<deadline:
                self.app.processEvents()
                time.sleep(.01)
            self.assertFalse(dialog.busy)
            test.assert_called_once()
            self.assertEqual(dialog.table.rowCount(),3)
            self.assertIn("超限 1",dialog.stats.text())
            self.assertIn("失败 1",dialog.stats.text())
            self.assertIn("最长 229.0 ms",dialog.stats.text())
            self.assertIsNone(self.w.checked)

    def test_interrupted_motion_has_priority_over_last_good_sample(self):
        w=self.w
        w.job='control'
        w.running=True
        row=Simulator().plc().sample()
        w.queue.put(row)
        w.queue.put(dict(issue='停车未确认'))
        w.poll()
        self.assertIn('停车未确认',w.message.text())
        w.queue.put((None,dict(commands=[['M11',1]],stop_confirmed=False,error='停车未确认')))
        w.poll()
        self.assertIn('待核实',w.link.text())
        self.assertFalse(w.go.isEnabled())
