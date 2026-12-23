import csv
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from rail_studio.calibrate import evaluate, check_report
from rail_studio.calibration import MANUAL, NOMINAL, WATCH, Result, Sample, Store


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
            Result([fit, measured(source=WATCH).tests[0]])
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

    def test_verify_fixed_scale_without_a_fit(self):
        sample = measured().tests[0]
        r = Result([sample], fixed_k=NOMINAL)
        self.assertTrue(r.passed)
        self.assertEqual(r.k, NOMINAL)
        self.assertAlmostEqual(r.mean_residual, sample.last_mm-sample.prediction(r.k))
        with self.assertRaises(ValueError):
            Result(measured().samples, fixed_k=NOMINAL)
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(ValueError):
                Store(d).save(r)
            path = Path(d)/"test.csv"
            r.export(path)
            with path.open(encoding="utf-8-sig", newline="") as f:
                k, tests, _ = check_report(csv.DictReader(f))
            self.assertEqual(k, NOMINAL)
            self.assertAlmostEqual(abs(tests[0][3]), r.max_residual)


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

    def test_unverified_cannot_be_saved(self):
        with self.assertRaises(ValueError):
            self.store.save(Result(measured().fit))
        self.assertFalse(self.store.settings.exists())
