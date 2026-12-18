import tempfile
import time
import unittest
from functools import partial
from pathlib import Path
from threading import Event
from unittest.mock import patch

from rail_studio import console_rail as app
from rail_studio.es3_sim import Simulator
from rail_studio.original_control import Session,Task


class Original(unittest.TestCase):
    def setUp(self):
        self.sim=Simulator()
        self.s=Session(self.sim.plc(),Task(-100,4))

    def test_both_directions(self):
        for mm in (100,-500):
            sim=Simulator()
            s=Session(sim.plc(),Task(mm,abs(mm)/50))
            result=s.run()
            self.assertLess(abs(result['error_mm']),10)
            self.assertLess(abs(result['time_error_s']),.1)
            self.assertTrue(s.stopped)
            self.assertEqual((sim.d[502],sim.m[500],sim.m[11],sim.m[12]),(2624,0,0,0))

    def test_estop_before(self):
        self.sim.x[2]=1
        with self.assertRaises(RuntimeError):self.s.run()
        self.assertFalse(self.sim.writes)

    def test_conflicting_modes_block_start(self):
        for m in (10,11,12,13,50,51,501):
            sim=Simulator()
            sim.m[m]=1
            with self.assertRaises(RuntimeError):Session(sim.plc(),self.s.task).run()
            self.assertFalse(sim.writes)

    def test_cancellation(self):
        self.sim.hook=lambda d:self.s.stop.set() if d.t>1 else None
        with self.assertRaisesRegex(RuntimeError,'手动'): self.s.run()
        self.assertTrue(self.s.stopped)

    def test_lost_ack(self):
        orig=self.sim.recv
        dropped=False
        def recv(n):
            nonlocal dropped
            if not dropped and ('M11',1) in self.sim.writes:
                dropped=True
                return b''
            return orig(n)
        self.sim.recv=recv
        with self.assertRaises(ConnectionError):self.s.run()
        self.assertTrue(self.s.stopped)
        self.assertEqual(self.sim.writes.count(('M11',1)),1)

    def test_write_limits(self):
        for k,v in [('M13',1),('D506',1),('D502',9999),('D502',157480),('M11',1),('M11',2)]:
            with self.assertRaises(ValueError):self.s.p.write(k,v)
        self.assertFalse(self.sim.writes)


class Desktop(unittest.TestCase):
    def test_lock(self):
        with tempfile.TemporaryDirectory() as d:
            with app.single_writer(Path(d)):
                with self.assertRaises(RuntimeError):
                    with app.single_writer(Path(d)):pass
            with app.single_writer(Path(d)):pass

    def test_stop_on_loss(self):
        dev=Simulator()
        dev.hook=lambda p:setattr(p,'drop',True) if p.t>1 else None
        with tempfile.TemporaryDirectory() as d,patch.object(app,'connect',return_value=dev.plc()):
            dev.close=lambda:None
            folder,data=app.trial('control',Task(100,2),Event(),lambda r:None,Path(d))
            self.assertFalse(data['stop_confirmed'])
            self.assertEqual(dev.writes.count(('M11',1)),1)
            self.assertIn('未确认',data['error'])
            self.assertTrue(list(Path(d).glob('before*')))
            self.assertTrue((folder/'trial.json').exists())

    def test_close(self):
        root=app.tk.Tk()
        root.withdraw()
        with tempfile.TemporaryDirectory() as d,patch.object(app,'connect',side_effect=AssertionError):
            window=app.Window(root)
            self.assertEqual(window.mode.current(),0)
            with patch.object(app,'trial',partial(app.trial,root=Path(d),pace=0)):
                window.start()
                window.start()
                window.close()
                self.assertTrue(window.stop.is_set())
                deadline=time.monotonic()+3
                while window.running and time.monotonic()<deadline:
                    root.update()
                    time.sleep(.02)
                self.assertFalse(window.running)
            root.destroy()
