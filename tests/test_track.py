"""Offline two-speed ring protocol, directional boundaries and failure paths."""
import csv
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from rail_studio import track
from rail_studio.console_rail import trial
from rail_studio.es3_sim import Simulator
from rail_studio.original_control import Task, Session, ZONE_ADDRS
from rail_studio.track_sim import TrackSim


class TwoSpeedTests(unittest.TestCase):
    def setUp(self):
        net=self.enterContext(patch("socket.create_connection",side_effect=AssertionError))
        self.addCleanup(net.assert_not_called)
        self.task=Task(400,10,stop_by='time',zones=(1050,)*4,curve_speed=10)
        self.d=Simulator()
        self.d.d.update(zip(ZONE_ADDRS,self.task.zones))
        self.d.selector=TrackSim()
        self.d.close=lambda:None
        self.root=Path(self.enterContext(TemporaryDirectory()))

    def test_limits(self):
        high=replace(self.task,mm=3000,seconds=1,curve_speed=200)
        self.assertEqual(high.hz,157479)
        self.assertEqual(high.curve_hz,10498)
        self.assertLessEqual(high.curve_hz/high.k,200)
        for speed in (0,1,float('nan'),200.001):
            with self.subTest(speed=speed), self.assertRaises(ValueError):
                replace(high,curve_speed=speed)
        for changes in [dict(mm=3000.001),dict(stop_by='segment'),dict(mm=100,curve_speed=110)]:
            with self.assertRaises(ValueError):replace(high,**changes)

    def test_old_plc_denied_before_any_write(self):
        self.d.selector=None
        with self.assertRaisesRegex(RuntimeError,"未检测到"):
            Session(self.d.plc(),replace(self.task,mm=-400)).run()
        self.assertFalse(self.d.writes)
        with patch('rail_studio.console_rail.connect',side_effect=self.d.plc):
            _,info=trial("check",self.task,Event(),lambda r:None,self.root)
            self.assertIn("未检测到",info["error"])
            self.assertNotIn("checked_at",info)
            self.assertEqual(info["commands"],[])

    def test_speed_selection_only_follows_endpoints(self):
        for sign,entry,exit in [(1,5,6),(-1,6,5)]:
            dev=Simulator()
            dev.m[500]=int(sign<0)
            fb=dev.selector=TrackSim()
            fb.automatic=False
            fb.request=[2100,0,525,0,dev.m[500],23,1,1]
            fb.step(dev,False)
            self.assertEqual(fb.state,track.ARMED)
            for pin,phase,hz in [(3,track.SEEK,525),(4,track.SEEK,525),(entry,track.CURVE,525),
                                 (exit,track.STRAIGHT,2100),(4,track.STRAIGHT,2100),
                                 (3,track.STRAIGHT,2100),(entry,track.CURVE,525)]:
                dev.x[pin]=1
                self.assertEqual(fb.step(dev,True),sign*hz)
                self.assertEqual(fb.state,phase)
                dev.x[pin]=0
                fb.step(dev,True)
            self.assertEqual(fb.events,3)

    def test_only_new_block_and_controls_written(self):
        for sign in (1,-1):
            d=Simulator()
            d.selector=TrackSim()
            d.d.update(zip(ZONE_ADDRS,self.task.zones))
            task=replace(self.task,mm=15000*sign,seconds=5,curve_speed=200)
            s=Session(d.plc(),task)
            s.preflight()
            self.assertFalse(d.writes)
            result=s.run()
            self.assertEqual(result["command_mm_s"],sign*3000)
            self.assertGreaterEqual(result["track_events"],4)
            self.assertTrue(result["exit_seen"])
            self.assertTrue(s.stopped)
            self.assertEqual(d.m[500],0)
            self.assertEqual(d.writes.count(("M11",1)),1)
            self.assertTrue(all(k in ("M11","M12","M500","D3120","D3126") for k,_ in d.writes))
            staged=[v for k,v in d.writes if k=="D3120"]
            self.assertEqual(staged[0][:5],(26407,2,10498,0,int(sign<0)))
            self.assertEqual(staged[1:],[(0,)*8])
            self.assertEqual(d.selector.state,track.READY)

    def test_distance_and_time_are_independent(self):
        for mode in ("time","distance"):
            a=replace(self.task,stop_by=mode)
            folder,info=trial("simulation",a,Event(),lambda _:None,self.root,0)
            self.assertFalse(info["error"],info["error"])
            res=info["result"]
            if mode=="distance":
                self.assertGreater(res["stop_request_s"],10)
                self.assertLess(abs(res["error_mm"]),5)
            else:
                self.assertLess(res["position_mm"],390)
                self.assertAlmostEqual(res["stop_request_s"],9.95)
            with (folder/'samples.csv').open(encoding='utf-8-sig') as f:
                phases={r['track_phase'] for r in csv.DictReader(f)}
            self.assertTrue({'寻找边界','直线','已停止'}<=phases)

    def test_missed_exit_never_accelerates(self):
        self.d.selector.automatic=False
        s=Session(self.d.plc(),self.task)
        res=s.run()
        self.assertEqual(res['track_events'],0)
        self.assertFalse(res['setpoint_seen'])
        self.assertAlmostEqual(res['command_mm_s'],self.task.curve_hz/self.task.k)
        self.assertTrue(s.stopped)

    def test_wrong_echo_never_starts(self):
        words=self.d.selector.words
        def corrupt():
            data=words()
            if data[3]==track.ARMED:data[6]+=1
            return data
        self.d.selector.words=corrupt
        with self.assertRaisesRegex(RuntimeError,"回读不符"):
            Session(self.d.plc(),self.task).run()
        self.assertNotIn(("M11",1),self.d.writes)

    def test_stale_plc_or_uncommissioned_limits_block_writes(self):
        fb=self.d.selector
        status=fb.words
        for offset,value in [(13,1),(18,0),(14,0),(16,100)]:
            def invalid():
                data=status()
                data[offset]=value
                if offset in (18,14):data[offset+1]=0
                return data
            fb.words=invalid
            with self.assertRaises(RuntimeError):
                Session(self.d.plc(),self.task).run()
            self.assertFalse(self.d.writes)

    def test_heartbeat_timeout_never_replays_start(self):
        s=Session(self.d.plc(),self.task)
        with patch.object(s.selector,"heartbeat",return_value=None):
            with self.assertRaisesRegex(RuntimeError,"心跳超时"):
                s.run()
        self.assertEqual(self.d.writes.count(('M11',1)),1)
        self.assertIn(('M12',1),self.d.writes)
        self.assertEqual(self.d.selector.state,track.FAULT)

    def test_real_run_boundary_order_by_position(self):
        # Approximate distances from the reverse low-speed observation.
        # Commands change at different times, so replay spatial events.
        d=self.d
        d.m[500]=1
        fb=d.selector
        fb.automatic=False
        fb.request=[2100,0,525,0,1,10,1,1]
        fb.step(d,False)
        hz=fb.step(d,True)
        for mm,pin,expected in [(144,5,-2100),(1505,4,-2100),(1984,3,-2100),(3196,6,-525)]:
            target=round(mm*self.task.k)
            while target-fb.pulses>1e-6:
                d.t+=min(.05,(target-fb.pulses)/abs(hz))
                fb.request[6]+=1
                self.assertEqual(fb.step(d,True),hz)
            d.x[pin]=1
            hz=fb.step(d,True)
            self.assertEqual(hz,expected)
            d.x[pin]=0
            fb.step(d,True)
        self.assertEqual(fb.events,2)

    def test_faults_inhibit_output(self):
        for fault in ('timeout','duplicate','both','guard','direction','request'):
            with self.subTest(fault=fault):
                d=Simulator()
                fb=d.selector=TrackSim()
                fb.automatic=False
                fb.request=[2100,0,525,0,0,1,1,1]
                fb.step(d,False)
                d.x[6]=1
                self.assertEqual(fb.step(d,True),2100)
                d.x[6]=0
                fb.step(d,True)
                if fault=='timeout':d.t=.26
                if fault=='duplicate':d.x[6]=1
                if fault=='both':d.x[5]=d.x[6]=1
                if fault=='guard':fb.pulses=fb.straight_limit
                if fault=='direction':d.m[500]=1
                if fault=='request':fb.request[0]+=1
                self.assertEqual(fb.step(d,True),0)
                self.assertEqual(fb.state,track.FAULT)
                self.assertEqual(fb.step(d,True),0)

    def test_cancel_no_restart(self):
        stop=Event()
        self.d.hook=lambda s:stop.set() if s.t>2 else None
        session=Session(self.d.plc(),self.task,stop)
        with self.assertRaisesRegex(RuntimeError,"手动停止"):session.run()
        self.assertTrue(session.stopped)
        self.assertEqual(self.d.writes.count(('M11',1)),1)
        self.assertEqual(self.d.selector.state,track.READY)
