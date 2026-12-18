"""Project-speed boundary checks against an in-memory DVP-ES3, never hardware."""
import struct
import tempfile
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import patch

from rail_studio.calibration import CONTROL, DEMO, NOMINAL
from rail_studio.calibration_capture import capture
from rail_studio.console_rail import trial
from rail_studio.es3_sim import Simulator
from rail_studio.limits import MAX_SEGMENT_MM, MIN_K, PLC_MAX_HZ
from rail_studio.original_control import Session, Task, verify
from rail_studio.zone_settings import to_hz


class ProjectSpeed(unittest.TestCase):
    def setUp(self):
        self.net = self.enterContext(patch("socket.create_connection", side_effect=AssertionError))
        self.addCleanup(self.net.assert_not_called)

    def test_segment_limits(self):
        task = Task(-3000, 1)
        self.assertEqual((task.speed, task.target, task.hz, task.sign), (3000, 157479, 157479, -1))
        self.assertEqual(Task(MAX_SEGMENT_MM, MAX_SEGMENT_MM/3000).speed, 3000)
        for mm, seconds in [(0, 1), (1, 1), (MAX_SEGMENT_MM+.01, 2), (-3000.01, 1),
                            (500, .99), (3000, 121), (float('nan'), 3)]:
            with self.subTest(mm=mm, seconds=seconds), self.assertRaises(ValueError):
                Task(mm, seconds)

    def test_k_and_plc_must_both_allow_the_frequency(self):
        self.assertEqual(Task(3000, 1, MIN_K).hz, 135000)
        self.assertEqual(Task(3000, 1, NOMINAL).hz, PLC_MAX_HZ)
        self.assertEqual(Task(3000, 1, 52.3453).hz, 157035)
        self.assertEqual(Task(2500, 1, 60).hz, 150000)
        with self.assertRaisesRegex(ValueError, '157479'):
            Task(3000, 1, 60)

    def test_double_word_order_and_restoration(self):
        for direction, distance, speed in [(1, 500, 200), (-1, 3000, 3000), (1, 3626, 3000)]:
            with self.subTest(direction=direction, distance=distance):
                dev = Simulator()
                dev.d.update({502:1050, 504:1050, 510:1050, 512:1050})
                dev.m[500] = int(direction > 0)
                dev.d[100] = -10469
                frames = []
                send = dev.sendall
                def log(frame):
                    if frame[7] == 16:
                        frames.append(frame[7:])
                    send(frame)
                dev.sendall = log
                task = Task(direction*distance, distance/speed)
                session = Session(dev.plc(), task)
                result = session.run()
                self.assertTrue(session.stopped)
                self.assertEqual(len(frames), 2)
                if speed == 3000:
                    self.assertEqual(frames[0], bytes.fromhex("10 01f6 0002 04 6727 0002"))
                lo, hi = struct.unpack(">HH", frames[0][-4:])
                self.assertEqual(lo+65536*hi, task.hz)
                self.assertEqual(frames[-1][-4:], bytes.fromhex("041a 0000"))
                self.assertEqual(dev.writes.count(("M11", 1)), 1)
                self.assertIn(("M12", 1), dev.writes)
                self.assertEqual(dev.d[506], direction*task.hz)
                self.assertEqual((dev.d[502], dev.m[500]), (1050, int(direction > 0)))
                self.assertAlmostEqual(result["stop_request_s"], task.seconds-task.lead, places=6)
                self.assertLess(abs(result["error_mm"]), .1)  # idealized fixed 50 ms stop
                verify(dev.plc().sample())  # D506 retains the prior command

    def test_preflight_and_interlocks_fail_closed(self):
        task = Task(3000, 1)
        for key in (502, 504, 510, 512):
            dev = Simulator()
            dev.d[key] = 157479
            with self.assertRaises(RuntimeError):
                Session(dev.plc(), task).run()
            self.assertFalse(dev.writes)
        for sensor in (1, 2, 3, 4, 5, 6):
            dev = Simulator()
            def trigger(sim):
                if sim.started and sim.t-sim.started > .3:
                    sim.x[sensor] = 1
            dev.hook = trigger
            with self.assertRaisesRegex(RuntimeError, '联锁|未恢复'):
                Session(dev.plc(), task).run()
            self.assertIn(("M12", 1), dev.writes)
            self.assertEqual(dev.writes.count(("M11", 1)), 1)

    def test_unmatched_frequency_cannot_be_written_or_started(self):
        dev = Simulator()
        plc = dev.plc()
        task = Task(3000, 1)
        with self.assertRaises(ValueError):
            plc.write("D502", 157479)
        with self.assertRaises(ValueError):
            plc.write("D502", 157478, start_task=task, cancel=Event())
        cancelled = Event()
        cancelled.set()
        with self.assertRaises(RuntimeError):
            plc.write("D502", 157479, start_task=task, cancel=cancelled)
        dev.d[502] = 157479 & 0xffff
        with self.assertRaises(RuntimeError):
            plc.write("M11", 1, start_task=task, cancel=Event())
        self.assertFalse(dev.writes)

    def test_during_motion_overspeed_or_delay_requests_stop(self):
        for key, value in [('D1200', 3001), ('D1200', -3001), ('D506', 157480),
                           ('D100', 150000), ('read_ms', 101)]:
            with self.subTest(key=key, value=value):
                dev = Simulator()
                plc = dev.plc()
                sample = plc.sample
                def anomaly():
                    row = sample()
                    if dev.started and dev.end is None and dev.t-dev.started > .25:
                        row[key] = value
                    return row
                plc.sample = anomaly
                with self.assertRaises((ValueError,RuntimeError)):
                    Session(plc, Task(3000,1)).run()
                self.assertIn(("M12",1),dev.writes)
                self.assertEqual(dev.writes.count(("M11",1)),1)

    def test_new_limits_do_not_enable_high_speed_calibration_or_persistent_setup(self):
        with self.assertRaises(ValueError):
            to_hz("3000", NOMINAL)
        for source in (CONTROL, DEMO):
            with self.assertRaisesRegex(ValueError, "校准"):
                capture(source,Task(3000,1),1,Event(),self.fail)

    def test_offline_simulation_records_full_speed_and_never_connects(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder, info = trial("simulation",Task(-3000,1),Event(),lambda r:None,Path(tmp),0)
            self.assertFalse(info["error"], info["error"])
            self.assertTrue(info["stop_confirmed"])
            self.assertAlmostEqual(info["result"]["position_mm"], -3000)
            self.assertAlmostEqual(info["result"]["command_mm_s"], -3000)
            self.assertAlmostEqual(info["result"]["peak_d1200_mm_s"], 1211*2.4765, places=2)
            report = (folder/"index.html").read_text(encoding="utf8")
            self.assertIn("非实测", report)
            self.assertIn("D1200 绝对峰值", report)
            self.assertIn("-157479", (folder/"samples.csv").read_text(encoding="utf-8-sig"))
