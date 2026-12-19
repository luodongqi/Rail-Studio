import unittest

from rail_studio.limits import NOMINAL
from rail_studio.zone_settings import to_hz


class SettingsTests(unittest.TestCase):
    def test_speed_limits(self):
        self.assertEqual(to_hz("20", 55), 1100)
        self.assertEqual(to_hz("50", NOMINAL), 2624)
        for v in ("50.001", "0", "1", "nan", "???"):
            with self.subTest(v=v), self.assertRaises(ValueError):
                to_hz(v, NOMINAL)
        for k in (44, 61, float("nan"), True):
            with self.assertRaises(ValueError):
                to_hz(20, k)
        with self.assertRaises(ValueError):
            to_hz(50, 60)
