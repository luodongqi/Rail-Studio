import unittest,tempfile
from pathlib import Path
from unittest.mock import patch
from threading import Event
from rail_studio import console_rail as app
from rail_studio.limits import PAIRS,solve,speed_check,hz_check
from rail_studio.original_control import Task,Session,speed_guard
from rail_studio.es3_sim import Simulator
from rail_studio.experiment import Move
from rail_studio.rail import plan


class Limits(unittest.TestCase):
    def test_modes(self):
        for pair in PAIRS:
            for reverse in (False,True):
                m=solve(pair,.1,5,2,'m','cm/s',reverse)
                self.assertEqual((m.mm,m.seconds,m.speed),(-100 if reverse else 100,5,20))

    def test_limit(self):
        for sign in (-1,1):
            self.assertEqual(speed_check(3000*sign),3000*sign)
            with self.assertRaises(ValueError):speed_check(sign*3000.000001)
            with self.assertRaises(ValueError):Task(sign*100,1)
            with self.assertRaises(ValueError):hz_check(sign*135001,60)
            with self.assertRaises(ValueError):plan(sign*5000,2,.5,10000,10000)
            with self.assertRaises(ValueError):plan(sign*2999.99,2.,1.,9999,10000,0.0032)
        self.assertEqual(solve(PAIRS[2],0,1,3,'mm','m/s').speed,3000)
        for pair in PAIRS:
            with self.assertRaises(ValueError):solve(pair,3.1,1,3.1,'m','m/s')

    def test_invalid(self):
        for value in ('nan','-inf','inf','-1',0,'','1e99999'):
            with self.assertRaises(ValueError):solve(PAIRS[1],100,None,value)

    def test_quantization(self):
        self.assertEqual(Task(100,2).hz,2624)
        with self.assertRaises(ValueError):Task(100,2,60)
        for k in (45,50,52.493,52.5):
            self.assertLessEqual(Task(-100,2,k).hz/k,50)

    def test_zone(self):
        for addr in (504,510,512):
            dev=Simulator()
            dev.d[addr]=3000
            with self.assertRaises(RuntimeError):Session(dev.plc(),Task(100,5)).run()
            self.assertEqual(dev.writes,[])

    def test_raw(self):
        dev=Simulator()
        with self.assertRaises(ValueError):dev.plc().write('M11',1)
        with self.assertRaises(ValueError):dev.plc().write('D502',157480)
        self.assertFalse(dev.writes)

    def test_feedback(self):
        r=Simulator().plc().sample()
        for key in ['D1200','D2000','D2002','D1000','D1002','D506','D502']:
            for v in (-999999,999999):
                with self.assertRaises(ValueError):speed_guard({**r,key:v})
        sim=Simulator()
        p=sim.plc()
        original=p.sample
        def high():
            row=original()
            if sim.t>1 and row['M21']:row['D1200']=-3001
            return row
        p.sample=high
        with self.assertRaises(ValueError):Session(p,Task(100,5)).run()
        self.assertIn(('M12',1),sim.writes)

    def test_profile(self):
        with patch.object(app,'connect',side_effect=AssertionError),tempfile.TemporaryDirectory() as tmp:
            move=Move(6000,3,1,3000,10000,52.493)
            path,_=app.trial('profile',move,Event(),lambda x:None,Path(tmp))
            self.assertTrue((path/'index.html').is_file())

    def test_unit_switch(self):
        root=app.tk.Tk()
        root.withdraw()
        try:
            w=app.Window(root)
            f=w.form
            f.distance_unit.current(2);f.switch()
            f.speed_unit.current(2);f.switch()
            self.assertEqual(f.task().mm,100)
            self.assertEqual(f.computed.get(),'0.02')
            f.pair.current(1);f.switch()
            self.assertEqual(f.task().seconds,5)
            f.direction.current(1);f.switch()
            f.vars[2].set('0.025')
            self.assertEqual(f.task().seconds,4)
            f.pair.current(2);f.switch()
            self.assertEqual(f.task().mm,-100)
            f.vars[2].set('3.001')
            with self.assertRaises(ValueError):f.task()
        finally:root.after_cancel(w.poll_id); root.destroy()

