import tempfile
import unittest
from pathlib import Path
from rail_studio import console_rail as app


class Desktop(unittest.TestCase):
    def test_lock(self):
        with tempfile.TemporaryDirectory() as d:
            with app.single_writer(Path(d)):
                with self.assertRaises(RuntimeError):
                    with app.single_writer(Path(d)):pass
            with app.single_writer(Path(d)):pass
