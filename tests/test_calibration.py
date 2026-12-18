import csv
import json
import os
import tempfile
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import patch

from rail_studio.calibrate import evaluate, check_report
from rail_studio.calibration import CONTROL, DEMO, MANUAL, NOMINAL, WATCH, Result, Sample, Store
from rail_studio.calibration_capture import capture, count_segment
from rail_studio.es3_sim import Simulator
from rail_studio.original_control import Session, Task


def measured(k=50, source=MANUAL):
    return Result([Sample(source, 100, 100+100*k, 800, 700, run="a"),
                   Sample(source, 0, -200*k, 700, 900, -200, run="b")])


class FitTests(unittest.TestCase):
    def test_independent_both_directions(self):
        samples = [Sample(MANUAL, 2, 5002, 500, 600),
                   Sample(MANUAL, 0, -10200, 800, 600)]
        result = Result(samples + [Sample(MANUAL, 0, 5080, 800, 901, 100)])
        self.assertAlmostEqual(result.k, 50.8)
        self.assertEqual((result.forward, result.reverse), (50, 51))
        self.assertTrue(result.warnings)
        self.assertEqual(result.max_error, 1)
        self.assertEqual(result.mean_error, 1)
        self.assertAlmostEqual(result.max_residual, 1)
        self.assertTrue(result.passed)

    def test_tolerance_checks_scale_and_target(self):
        s = Sample(MANUAL, 0, 5000, 0, 100)
        self.assertFalse(Result([s]).passed)
        for bad in (Sample(MANUAL, 0, 4200, 0, 100, 100),
                    Sample(MANUAL, 0, 5000, 0, 100, 120)):
            self.assertFalse(Result([s, bad]).passed)
        self.assertTrue(Result([s, Sample(MANUAL, 0, -5000, 0, 110, -100)]).passed)
        for invalid in (float("nan"), float("inf"), 0, -1, True):
            with self.assertRaises(ValueError):
                Result([s], invalid)

    def test_bad_sample(self):
        for args in [(0, 5000, 0, 0), (0, 0, 0, 100), (0, 10, 0, float("inf")),
                     (0, 5000, 0, 100, -100), (0, 1000, 0, 5), (0, 4400, 0, 100),
                     (-2**31, 2**31-1, 0, 100), (0, 5000.3, 0, 100)]:
            with self.assertRaises(ValueError):
                Sample(MANUAL, *args)
        fit, test = measured().samples
        with self.assertRaises(ValueError):
            Result([fit, measured(source=DEMO).tests[0]])
        with self.assertRaises(ValueError):
            Result([fit, test, test])
        with self.assertRaises(ValueError):
            Result([test, fit])

    def test_round_trip_csv(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)/"test.csv"
            r = Result(measured().samples, 0.75)
            r.export(path)
            with path.open(encoding="utf-8-sig", newline="") as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(evaluate(rows), (50., [(3, -200., 0., 0.)]))
            self.assertEqual(check_report(rows)[2], .75)
            self.assertEqual(rows[1]["起点读数mm"], "700")
            self.assertEqual(rows[1]["整组结论"], "通过")


class ConfigTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(tmp.name)

    def test_restore(self):
        s = self.store
        self.assertEqual(s.load().k, NOMINAL)
        first = s.save(measured(53))
        second = s.save(measured(51))
        self.assertEqual(Store(s.root).load(), second)
        self.assertEqual(s.activate(first.key), first)
        self.assertEqual(s.load(), first)
        s.activate()
        self.assertEqual(Store(s.root).load().k, NOMINAL)
        self.assertEqual(set(s.keys()), {first.key, second.key})
        self.assertEqual(s.read(first.key)[1].samples, measured(53).samples)

    def test_damaged_record_or_settings(self):
        s = self.store
        active = s.save(measured())
        path = s.history/(active.key+".json")
        data = json.loads(path.read_text(encoding="utf8"))
        data["k"] = 59
        path.write_text(json.dumps(data), encoding="utf8")
        self.assertTrue(s.load().warning)
        self.assertEqual(s.load().k, NOMINAL)
        with self.assertRaises(ValueError):
            s.activate(active.key)
        for broken in ("{", "[]", '{"version":1,"active":"../abc"}'):
            s.settings.write_text(broken, encoding="utf8")
            self.assertTrue(s.load().warning)
        s.activate()
        self.assertFalse(s.load().warning)

    def test_failure_does_not_overwrite(self):
        s = self.store
        original = s.save(measured(48))
        with patch("rail_studio.calibration.os.replace", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                s.activate()
        self.assertEqual(s.load(), original)
        self.assertEqual({p.name for p in s.root.iterdir()}, {"settings.json", "calibration_history"})

    def test_unverified_or_demo_cannot_be_saved(self):
        for result in (measured(source=DEMO), Result(measured().fit)):
            with self.assertRaises(ValueError):
                self.store.save(result)
        self.assertFalse(self.store.settings.exists())

    def test_command_line_defaults_and_override(self):
        import runpy
        import sys
        from rail_studio import experiment
        before = Path.cwd()
        self.addCleanup(os.chdir, before)
        os.chdir(self.store.root)
        with patch.dict(os.environ, LOCALAPPDATA=str(self.store.root)):
            Store().save(measured(51))
            for override, k in [([], 51), (["--ppm", "53"], 53)]:
                with patch.object(sys, "argv", ["experiment.py", "demo", *override]):
                    out = runpy.run_path(experiment.__file__, run_name="__main__")
                self.assertEqual(out["move"].k, k)
            self.assertEqual(Store().load().k, 51)


class CountTests(unittest.TestCase):
    def test_demo_uses_actual_terminal_count(self):
        with patch("socket.create_connection", side_effect=AssertionError):
            t = Task(-100, 5)
            counts = capture(DEMO, t, -1, Event(), self.fail)
        self.assertEqual(counts.start, 0)
        self.assertNotEqual(counts.end, -t.target)
        self.assertLess(counts.end, 0)

    def test_readonly_reset_and_lag(self):
        for sign in (1, -1):
            with tempfile.TemporaryDirectory() as root:
                sim = Simulator()
                sim.d[100] = -25000
                sim.close = lambda: None
                def start(s):
                    if s.t >= .50 and s.started is None:
                        s.started, s.end = s.t, s.t+2
                        s.d[506] = sign*1000
                sim.hook = start
                with patch("rail_studio.calibration_capture.connect", return_value=sim.plc()):
                    c = capture(WATCH, None, sign, Event(), lambda row: None, Path(root))
                self.assertEqual((c.before_reset, c.start, c.end), (-25000, 0, 2000*sign))
                self.assertFalse(sim.writes)

    def test_readonly_jog_no_reset(self):
        sim = Simulator()
        sim.d[100] = 400
        sim.close = lambda: None
        def jog(s):
            s.d[100] = 400+round(1000*min(2, max(0, s.t-.5)))
        sim.hook = jog
        with tempfile.TemporaryDirectory() as root, patch("rail_studio.calibration_capture.connect", return_value=sim.plc()):
            c = capture(WATCH, None, 1, Event(), lambda row: None, Path(root))
        self.assertEqual((c.before_reset, c.start, c.end), (None, 400, 2400))
        self.assertFalse(sim.writes)

    def test_invalid_segments(self):
        sim = Simulator()
        session = Session(sim.plc(), Task(100, 5))
        session.run()
        rows = [r for r in session.rows if not r["phase"].startswith("恢复")]
        count_segment(rows, 1, "ok")
        for idx, update in [(12, dict(D100=0)), (13, dict(D100=8888888)),
                            (-5, dict(D100=0)), (14, dict(X2=1)), (14, dict(t_s=2.5))]:
            altered = rows.copy()
            altered[idx] = dict(rows[idx], **update)
            with self.assertRaises(ValueError):
                count_segment(altered, 1, "bad")
        with self.assertRaises(ValueError):
            count_segment(rows, -1, "wrong direction")

    def test_control_stops_or_rejects(self):
        for cancel in (False, True):
            sim = Simulator()
            sim.close = lambda: None
            sim.d[100] = 12345
            stop = Event()
            if cancel:
                sim.hook = lambda dev: stop.set() if dev.t > 1 else None
            with tempfile.TemporaryDirectory() as root, patch("rail_studio.console_rail.connect", return_value=sim.plc()):
                args = (CONTROL, Task(100, 5), 1, stop, lambda row: None, Path(root))
                if cancel:
                    with self.assertRaises(RuntimeError):
                        capture(*args)
                else:
                    counts = capture(*args)
                    self.assertEqual(counts.before_reset, 12345)
                    self.assertEqual(counts.end, sim.d[100])
                    self.assertTrue((Path(root)/counts.run/"trial.json").exists())
                self.assertIn(("M12", 1), sim.writes)
