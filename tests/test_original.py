import unittest
from rail_studio.es3_sim import Simulator
from rail_studio.original_control import Session,Task


class Original(unittest.TestCase):
    def setUp(self):
        self.sim=Simulator()
        self.s=Session(self.sim.plc(),Task(-100,4))

    def test_both_directions(self):
        for mm in (100,-100,500,-500):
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

    def test_mode(self):
        for m in (10,11,12,13,50,51,501):
            sim=Simulator()
            sim.m[m]=1
            with self.assertRaises(RuntimeError):Session(sim.plc(),self.s.task).run()
            self.assertFalse(sim.writes)

    def test_sensor(self):
        for bit in range(1,7):
            sim=Simulator()
            sim.hook=lambda dev: dev.x.update({bit:1}) if dev.t>1 else None
            with self.assertRaises(RuntimeError):Session(sim.plc(),self.s.task).run()
            self.assertIn(('M12',1),sim.writes)

    def test_cancellation(self):
        self.sim.hook=lambda d:self.s.stop.set() if d.t>1 else None
        with self.assertRaisesRegex(RuntimeError,'手动'): self.s.run()
        self.assertTrue(self.s.stopped)

    def test_disconnect(self):
        def hook(dev):
            if dev.t>1:dev.drop=True
        self.sim.hook=hook
        with self.assertRaisesRegex(RuntimeError,'未确认'):self.s.run()
        self.assertEqual(self.sim.writes.count(('M11',1)),1)
        self.assertFalse(self.s.stopped)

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

    def test_bad_task(self):
        for args in [(0,1),(1000,2),(500,0),(1,1),(float('nan'),3)]:
            with self.assertRaises(ValueError):Task(*args)

    def test_write_limits(self):
        for k,v in [('M13',1),('D506',1),('D502',9999),('M11',2)]:
            with self.assertRaises(ValueError):self.s.p.write(k,v)
        self.assertFalse(self.sim.writes)
import tempfile
from pathlib import Path
from unittest.mock import patch
from rail_studio import console_rail as app
from threading import Event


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
            self.assertIn('未确认',data['error'])
            self.assertTrue(list(Path(d).glob('before*')))
            self.assertTrue((folder/'trial.json').exists())

    def test_no_writes_preflight(self):
        dev=Simulator()
        dev.close=lambda:None
        with tempfile.TemporaryDirectory() as d,patch.object(app,'connect',return_value=dev.plc()):
            folder,data=app.trial('check',Task(100,2),Event(),lambda r:None,Path(d))
            self.assertFalse(data['error'])
            self.assertFalse(dev.writes)

    def test_simulation_report(self):
        with tempfile.TemporaryDirectory() as d,patch.object(app,'connect',side_effect=AssertionError):
            folder,data=app.trial('simulation',Task(100,2),Event(),lambda r:None,Path(d),0)
            self.assertTrue(data['stop_confirmed'])
            self.assertIn('非实测',(folder/'index.html').read_text(encoding='utf8'))

    def test_close(self):
        root=app.tk.Tk()
        root.withdraw()
        with tempfile.TemporaryDirectory() as d,patch.object(app,'connect',side_effect=AssertionError):
            window=app.Window(root)
            self.assertEqual(window.mode.current(),0)
            def run(*args):
                return app._trial(*args,Path(d),0)
            with patch.object(app,'trial',side_effect=run):
                window.start()
                window.start()
                window.close()
                self.assertTrue(window.stop.is_set())
                import time
                deadline=time.monotonic()+3
                while window.running and time.monotonic()<deadline:
                    root.update()
                    time.sleep(.02)
                self.assertFalse(window.running)
            root.destroy()
