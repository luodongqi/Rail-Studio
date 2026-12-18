import unittest

from rail_studio import console_rail as app
from rail_studio.es3_sim import Simulator
from rail_studio.limits import PAIRS, hz_check, solve
from rail_studio.original_control import Task, speed_guard


class Limits(unittest.TestCase):
    def test_modes(self):
        for pair, values in zip(PAIRS, ((.1, 5, None), (.1, None, 2), (None, 5, 2))):
            motion = solve(pair, *values, distance_unit='m', speed_unit='cm/s', reverse=True)
            self.assertEqual((motion.mm, motion.seconds, motion.speed), (-100, 5, 20))

    def test_invalid_speed(self):
        for value in ('nan', 0, '', 3001):
            with self.assertRaises(ValueError):
                solve(PAIRS[1], 100, None, value)

    def test_calibration_frequency(self):
        self.assertEqual(Task(100, 2).hz, 2624)
        with self.assertRaises(ValueError):
            Task(100, 2, 60).check_calibration()
        for hz, k in [(-135001, 45), (157480, 60)]:
            with self.assertRaises(ValueError):
                hz_check(hz, k)

    def test_feedback(self):
        row = Simulator().plc().sample()
        for key in ('D1200', 'D2000', 'D2002', 'D1000', 'D1002', 'D506', 'D502'):
            for value in (-999999, 999999):
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    speed_guard({**row, key: value})

    def test_classic_unit_switch(self):
        root = app.tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        window = app.Window(root)
        root.after_cancel(window.poll_id)
        form = window.form
        form.distance_unit.current(2)
        form.speed_unit.current(2)
        form.switch()
        self.assertEqual(form.task().mm, 100)
        form.pair.current(1)
        form.direction.current(1)
        form.switch()
        form.vars[2].set('0.025')
        self.assertEqual(form.task().seconds, 4)
        form.vars[2].set('3.001')
        with self.assertRaises(ValueError):
            form.task()
