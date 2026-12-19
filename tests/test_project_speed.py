import unittest

from rail_studio.limits import MAX_SEGMENT_MM, MIN_K, NOMINAL, PLC_MAX_HZ
from rail_studio.original_control import Task
from rail_studio.zone_settings import to_hz


class ProjectSpeed(unittest.TestCase):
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

    def test_new_limits_do_not_enable_high_speed_calibration_or_persistent_setup(self):
        with self.assertRaises(ValueError):
            to_hz("3000", NOMINAL)
        with self.assertRaisesRegex(ValueError, "校准"):
            Task(3000,1).check_calibration()
