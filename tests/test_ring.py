"""Ring stop policies, sensor transitions and logs, with no network access."""
import csv
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from threading import Event
from unittest.mock import patch

from rail_studio import console_rail
from rail_studio.es3_sim import Simulator
from rail_studio.limits import PAIRS, solve
from rail_studio.original_control import Session, Task, ZONE_ADDRS


class RingTests(unittest.TestCase):
    def setUp(self):
        net = self.enterContext(patch("socket.create_connection", side_effect=AssertionError))
        self.addCleanup(net.assert_not_called)
        self.zones = (1050, 10499, 1050, 1050)

    def device(self):
        dev = Simulator()
        dev.ring = True
        dev.close = lambda: None
        dev.d.update(zip(ZONE_ADDRS, self.zones))
        return dev

    def test_integration_both_directions_and_stop_rules(self):
        for sign in (1, -1):
            for policy in ("distance", "time"):
                dev = self.device()
                task = Task(sign*3000, 15, stop_by=policy, zones=self.zones)
                session = Session(dev.plc(), task)
                res = session.run()
                self.assertTrue(session.stopped)
                self.assertEqual(dev.writes.count(("M11", 1)), 1)
                self.assertIn(("M12", 1), dev.writes)
                self.assertFalse([x for x in dev.writes if x[0].startswith("D")])
                self.assertEqual(dev.m[500], 0)
                self.assertEqual(tuple(dev.d[k] for k in ZONE_ADDRS), self.zones)
                if policy == "distance":
                    self.assertIsNone(res["time_error_s"])
                    self.assertLess(abs(res["error_mm"]), 12)
                    self.assertGreater(res["stop_request_s"], 18)
                else:
                    self.assertAlmostEqual(res["stop_request_s"],14.95)
                    self.assertLess(abs(res["position_mm"]),2400)
                    self.assertIsNone(res["error_mm"])

    def test_first_confirmed_set_must_match_new_readings(self):
        task = Task(1000, 5, stop_by="time")
        dev = self.device()
        Session(dev.plc(),task).preflight()
        with self.assertRaisesRegex(RuntimeError, "缺少"):
            Session(dev.plc(), task).run()
        approved = replace(task, zones=self.zones)
        dev.d[510] += 1
        with self.assertRaisesRegex(RuntimeError, "变化"):
            Session(dev.plc(),approved).run()
        dev.d[504] = 1000
        Session(dev.plc(),task).preflight()
        self.assertFalse(dev.writes)

    def test_does_not_disable_interlocks_or_allow_unapproved_speed(self):
        for key, value in [("D506",999),("D506",-1050),("M501",1),("X1",1),("X2",1),
                           ("M12",1),("D512",1200),("X5",1),("D100",0),("read_ms",201)]:
            with self.subTest(key=key):
                task = Task(2000,10,stop_by="time",zones=self.zones)
                dev = self.device()
                plc = dev.plc()
                sample = plc.sample
                def change():
                    row = sample()
                    if dev.started and dev.end is None and dev.t-dev.started > 1.2:
                        row[key] = value
                    return row
                plc.sample = change
                session = Session(plc,task)
                with self.assertRaises((RuntimeError,ValueError)):
                    session.run()
                self.assertIn(("M12",1),dev.writes)
                self.assertTrue(session.stopped)

    def test_no_exit_signal_does_not_claim_high_command(self):
        for sign,sensor in ((1,"X6"),(-1,"X5")):
            dev=self.device()
            dev.ring=False  # stay at D502 for the whole interval
            dev.d[504]=1050
            task=Task(sign*15000,5,stop_by="time",zones=(1050,)*4)
            result=Session(dev.plc(),task).run()
            self.assertAlmostEqual(result["command_mm_s"],sign*1050/task.k)
            self.assertEqual(result["straight_setpoint_mm_s"],sign*3000)
            self.assertFalse(result["setpoint_seen"])
            self.assertIn("未采到出弯信号 "+sensor,console_rail.speed_summary(result))
            self.assertEqual(dev.d[504],1050)

    def test_units_and_count_limit(self):
        m = solve(PAIRS[2], "", 1, 20, time_unit="时")
        self.assertEqual((m.seconds, m.mm), (3600, 72000))
        with self.assertRaises(ValueError):
            Task(m.mm, m.seconds, stop_by="time").check_calibration()
        with self.assertRaises(ValueError):
            Task(3000*4*3600,4*3600,stop_by="time")
        with self.assertRaises(ValueError):
            Task(72000,3600)
        with self.assertRaises(ValueError):
            Task(100,2,stop_by="forever")

    def test_temporary_straight_speed_full_word_and_restore(self):
        for sign in (-1,1):
            dev=self.device()
            dev.d[504]=1050
            task=Task(sign*12000,4,stop_by="time",zones=(1050,)*4)
            frames=[]
            send=dev.sendall
            def log(packet):
                if packet[7]==16:frames.append(packet[7:])
                send(packet)
            dev.sendall=log
            stored=[]
            session=Session(dev.plc(),task,save_original=stored.append)
            session.preflight()
            self.assertFalse(dev.writes)
            session.run()
            self.assertEqual(stored[0]["D504"],1050)
            self.assertEqual(frames,[bytes.fromhex("10 01f8 0002 04 6727 0002"),
                                     bytes.fromhex("10 01f8 0002 04 041a 0000")])
            self.assertTrue(session.d504_restored and session.stopped)
            self.assertEqual(dev.d[504],1050)
            self.assertIn(sign*157479,[r["D506"] for r in session.rows])
            self.assertIn(sign*1050,[r["D506"] for r in session.rows])

    def test_straight_speed_cancel_and_external_change(self):
        for changed in (False,True):
            dev=self.device()
            dev.d[504]=1050
            stop=Event()
            def hook(s):
                if s.started and s.t-s.started>1.1:
                    if changed:s.d[504]=800
                    stop.set()
            dev.hook=hook
            session=Session(dev.plc(),Task(12000,4,stop_by="time",zones=(1050,)*4),stop)
            with self.assertRaises(RuntimeError):session.run()
            self.assertTrue(session.stopped)
            self.assertEqual(dev.d[504],800 if changed else 1050)
            self.assertEqual(session.d504_restored,not changed)

    def test_no_start_or_replay_on_lost_speed_ack(self):
        dev=self.device()
        dev.d[504]=1050
        recv=dev.recv
        def drop(n):
            if dev.writes:raise TimeoutError()
            return recv(n)
        dev.recv=drop
        session=Session(dev.plc(),Task(12000,4,stop_by="time",zones=(1050,)*4))
        with self.assertRaisesRegex(RuntimeError,"D504 写入未确认"):session.run()
        self.assertEqual(dev.writes,[("D504",157479)])
        self.assertIsNone(dev.started)

    def test_long_run_keeps_all_csv_points_and_bounds_plot_size(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            task = Task(6400,320,stop_by="time")
            folder, detail = console_rail.trial("simulation",task,Event(),lambda r:None,root,0)
            self.assertFalse(detail["error"],detail["error"])
            self.assertTrue(detail["stop_confirmed"])
            with (folder/"samples.csv").open(encoding="utf-8-sig") as stream:
                count = sum(1 for _ in csv.DictReader(stream))
            meta = json.loads((folder/"meta.json").read_text(encoding="utf8"))
            self.assertGreater(count,6000)
            self.assertEqual(count,meta["count"])
            self.assertGreater(meta["plot_stride"],1)
            self.assertIn("D1200 绝对峰值", meta["info"])

    def test_log_failure_before_start_prevents_motion(self):
        dev = self.device()
        with tempfile.TemporaryDirectory() as tmp, patch.object(console_rail,"connect",side_effect=dev.plc), \
             patch.object(console_rail,"record",side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                console_rail.trial("control",Task(1000,5,stop_by="distance",zones=self.zones),
                                   Event(),lambda r:None,Path(tmp))
        self.assertFalse(dev.writes)
