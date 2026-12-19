import unittest
from rail_studio import rail


class TestRail(unittest.TestCase):
    def test_trapezoid_and_triangle(self):
        self.assertEqual(rail.plan(6000,3,1,3000,10000,52.493),(6000,3000,3000,314958))
        self.assertEqual(rail.plan(-10,2,1,10,10),(-10,-10,10,None))

    def test_limits(self):
        for args in [(0,1,1,1,1),(10,1,1,10,10),(10,2,1,9,10),(10,2,1,10,9),
                     (0.01,2,1,10,10,1),(-5000,2,.5,10000,10000),
                     (2999.99,2,1,9999,10000,.0032)]:
            with self.assertRaises(ValueError):
                rail.plan(*args)
