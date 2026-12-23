import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from rail_studio import console_rail as app
from rail_studio.original_control import Task, check_stationary, verify, zone_inputs


class Stationary(unittest.TestCase):
    def test_calibration_requires_low_speed_readback_before_start(self):
        # Stationary read, 2026-12-21 17:44:58.440. Stored project speeds are still present.
        row = dict(D0=3, D100=36741, D200=0, D202=0, D506=-10498, D1000=0, D1002=0,
                   D1200=0, D2000=0, D2002=-199.9885711669922, X1=0, X2=0, X3=0, X4=0,
                   X5=0, X6=0, M10=0, M11=0, M12=0, M13=0, M21=0, M50=0, M51=0, M500=1,
                   M501=0, SM460=0, D502=10498, D504=78740, D510=78740, D512=78740,
                   read_ms=19.33389999976498)
        ordinary = Task(-200, 10)
        with self.assertRaisesRegex(RuntimeError, "D502"):
            verify(row, ordinary, applied=False)
        plan = replace(ordinary, map_zones=True, calibration_speed=20)
        verify(row, plan, applied=False)
        bound = replace(plan, zones=(10498, 78740, 78740, 78740),
                        checked_position=row["D100"], start_inputs=zone_inputs(row))
        verify(row, bound, applied=False)
        self.assertFalse(bound.ring)
        self.assertEqual(bound.running_zones, (1050,)*4)
        with self.assertRaisesRegex(RuntimeError, "分区速度"):
            verify(row, bound)
        with self.assertRaises(ValueError):
            replace(bound, seconds=2)

    def test_stop_on_s4(self):
        # 2026-12-18, 21:16:08.115 (stopping) and 21:16:13.730 (preflight).
        common = dict(X1=0, X2=0, X3=0, X4=0, X5=0, X6=1, M10=0, M11=0, M12=0,
                      M13=0, M21=0, M50=0, M51=0, M501=0, D200=0, D202=0, SM460=0)
        stopping = dict(common, D1000=12, D1200=29.717998504638672, read_ms=17.20279990695417)
        stopped = dict(common, D0=3, D100=207674, D1000=0, D1002=0, D1200=0, D2000=0,
                       D2002=-20.002666473388672, D506=-1050, read_ms=16.507599968463182,
                       D502=1050, D504=1050, D510=1050, D512=1050, M500=1)
        with self.assertRaisesRegex(RuntimeError, "尚未空闲"):
            check_stationary(stopping)
        task = Task(600000, 600, stop_by="time", curve_speed=100, map_zones=True)
        verify(stopped, task, applied=False)
        check_stationary(stopped, ('X6',))
        with self.assertRaisesRegex(RuntimeError, "变速输入"):
            check_stationary(stopped, ())
        # The preceding input sample at 21:16:08.048 was clear.
        clear = dict(X3=0, X4=0, X5=0, X6=0)
        self.assertEqual(zone_inputs(stopping, clear), ('X6',))
        self.assertEqual(zone_inputs(stopped, stopping), ())


class Desktop(unittest.TestCase):
    def test_lock(self):
        with tempfile.TemporaryDirectory() as d:
            with app.single_writer(Path(d)):
                with self.assertRaises(RuntimeError):
                    with app.single_writer(Path(d)):pass
            with app.single_writer(Path(d)):pass
