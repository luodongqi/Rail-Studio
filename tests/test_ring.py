import unittest
from dataclasses import replace

from rail_studio.limits import PAIRS, solve
from rail_studio.original_control import Task


class RingTests(unittest.TestCase):
    def test_start_gear_and_limits(self):
        task = Task(-700, 7, stop_by="distance", curve_speed=20, marked_straight=True,
                    zones=(10498, 78740, 78740, 78740))
        self.assertEqual(task.running_zones, task.zones)
        self.assertEqual(task.start_gear, 1)
        marked = replace(task, start_inputs=())
        self.assertEqual(marked.start_gear, 2)
        self.assertEqual(replace(marked, start_inputs=('X6',)).start_gear, 1)
        self.assertEqual(replace(marked, marked_straight=False).start_gear, 1)
        limit = replace(marked, mm=3000, seconds=1, curve_speed=100)
        self.assertEqual((limit.hz, limit.curve_hz), (157479, 5249))
        with self.assertRaises(ValueError):
            replace(limit, curve_speed=100.01)

    def test_selector_warns_about_unused_oem_speeds(self):
        task = Task(800, 4, k=50, stop_by="distance", curve_speed=4.1,
                    zones=(10498, 78740, 78740, 78740))
        self.assertIn("D502=10498", task.confirmation())
        with self.assertRaises(ValueError):
            replace(task, map_zones=True)
        with self.assertRaises(ValueError):
            replace(task, zones=(10498, 157480, 78740, 78740))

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

    def test_mapped_speed_limits(self):
        task = Task(8000, 10, stop_by="time", curve_speed=200, map_zones=True,
                    zones=(10498, 78740, 78740, 78740))
        self.assertEqual(task.running_zones, (10498, 41994, 41994, 41994))
        for changes in (dict(curve_speed=201), dict(curve_speed=0), dict(mm=1000),
                        dict(zones=(10499, 1050, 1050, 1050)),
                        dict(zones=(1050, 1050, 157480, 1050)),
                        dict(k=50, zones=(10001, 1050, 1050, 1050))):
            with self.subTest(**changes), self.assertRaises(ValueError):
                replace(task, **changes)
