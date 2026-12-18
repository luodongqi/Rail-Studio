"""Original PLC speed mapping. Exercise the real wire codec on memory only."""
import csv
import json
import struct
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from threading import Event
from unittest.mock import patch

from rail_studio import console_rail
from rail_studio.es3_sim import Simulator
from rail_studio.original_control import Task, Session, ZONE_ADDRS
from rail_studio.limits import MAX_SEGMENT_MM


class Device(Simulator):
    def __init__(self):
        super().__init__()
        self.map_zones=True
        self.d.update({502:1050,504:1050,510:1050,512:1050,508:1234,500:5678})
        self.frames=[]

    def close(self):
        pass

    def sendall(self,frame):
        fc,addr,count=struct.unpack_from(">BHH",frame,7)
        if addr>=3100 and fc==3:
            raise AssertionError("legacy device was queried for selector")
        if fc==16:
            assert addr in ZONE_ADDRS and count==2
            self.frames.append(frame[7:])
        super().sendall(frame)


class MappedTests(unittest.TestCase):
    def setUp(self):
        net=self.enterContext(patch("socket.create_connection",side_effect=AssertionError))
        self.addCleanup(net.assert_not_called)
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.dev=Device()
        self.task=Task(-30000,10,stop_by='time',zones=(1050,)*4,curve_speed=100,map_zones=True)
        self.stop=Event()

    def trial(self):
        with patch.object(console_rail,'connect',side_effect=self.dev.plc):
            return console_rail.trial("control",self.task,self.stop,lambda row:None,self.root)

    def test_limits_and_isolation(self):
        a=self.task
        self.assertEqual(a.running_zones,(5249,157479,157479,157479))
        for args in [dict(curve_speed=None),dict(zones=(1050,1050,3000,1050))]:
            with self.assertRaises(ValueError):replace(a,**args)
        for key in ('D502','D504','D510','D512'):
            with self.assertRaises(ValueError):
                self.dev.plc().write(key,157479)
            with self.assertRaises(ValueError):
                self.dev.plc().write(key,5000,start_task=a,cancel=self.stop)
        self.assertFalse(self.dev.writes)

    def test_legacy_10s_full_profile_and_backup(self):
        d=self.dev
        Session(d.plc(),replace(self.task,zones=())).preflight()
        self.assertFalse(d.writes)
        folder,info=self.trial()
        self.assertFalse(info['error'],info['error'])
        self.assertTrue(info['stop_confirmed'] and info['mapping_verified'] and info['mapping_restored'])
        b=json.loads((self.root/info['backup']).read_text(encoding='utf8'))
        self.assertEqual(b['mapped_hz'],list(self.task.running_zones))
        self.assertEqual(b['original'],dict(D502=1050,D504=1050,D510=1050,D512=1050,M500=0))
        self.assertEqual(d.writes.count(('M11',1)),1)
        self.assertEqual(len(d.frames),8)
        for i,addr in enumerate(ZONE_ADDRS):
            self.assertEqual(d.frames[i],struct.pack(">BHHBHH",16,addr,2,4,5249 if i==0 else 26407,0 if i==0 else 2))
            self.assertEqual(d.frames[-i-1],struct.pack(">BHHBHH",16,addr,2,4,1050,0))
            self.assertEqual(d.d[addr],1050)
        self.assertEqual((d.d[500],d.d[508],d.m[500]),(5678,1234,0))
        with (folder/'samples.csv').open(encoding='utf-8-sig') as stream:
            moving=[r for r in csv.DictReader(stream) if r['phase']=='运动']
        self.assertEqual({int(r['D506']) for r in moving},{-5249,-157479})
        self.assertAlmostEqual(info['result']['stop_request_s'],9.95)

    def test_sensor_passages_in_both_directions(self):
        for sign,pins in ((1,[6,3,4,5]),(-1,[5,4,3,6])):
            d=Device()
            a=Task(sign*3170,3170/40,stop_by='distance',zones=self.task.zones,
                   curve_speed=10,map_zones=True)
            observed=[]
            def collect(row):
                if row['phase']=='运动':
                    for pin in pins:
                        if row[f'X{pin}'] and (not observed or observed[-1][0]!=pin):
                            observed.append((pin,row['D506']))
            session=Session(d.plc(),a,notify=collect)
            session.run()
            self.assertTrue(session.stopped)
            # The 3170 mm route includes the next exit at 10 + 3051 + 100 mm.
            self.assertEqual(observed,list(zip(pins+pins[:1],[2100*sign]*3+[525*sign,2100*sign])))
            self.assertTrue(session.mapping_restored)

    def test_no_unnecessary_writes(self):
        a=replace(self.task,mm=200,curve_speed=20)
        session=Session(self.dev.plc(),a)
        session.run()
        self.assertFalse(self.dev.frames)
        self.assertTrue(session.mapping_verified)

    def test_observe_full_command_sequence_before_timed_stop(self):
        for sign in (1,-1):
            with self.subTest(sign=sign):
                self.dev=Device()
                self.task=replace(self.task,mm=sign*9000,seconds=3)
                folder,info=self.trial()
                self.assertFalse(info['error'])
                trace=info['curve_trace']
                self.assertEqual(trace['cycles'],1)
                cycle=trace['first_cycle']
                self.assertLess(cycle['entry_s'],cycle['exit_s'])
                self.assertLess(cycle['exit_s'],trace['m12_s'])
                self.assertEqual(trace['last_motion_hz'],sign*self.task.hz)
                self.assertLessEqual(trace['last_motion_s'],trace['m12_s'])
                self.assertLess(trace['m12_s'],trace['first_stop_s'])
                self.assertIn('直线→弯道→直线',trace['summary'])
                self.assertIn(trace['summary'],(folder/'index.html').read_text(encoding='utf8'))
                self.assertEqual(json.loads((folder/'trial.json').read_text(encoding='utf8'))['curve_trace'],trace)
                self.assertEqual(self.dev.writes.count(('M12',1)),1)
                self.assertAlmostEqual(info['result']['stop_request_s'],2.95)

    def test_second_read_disambiguates_command_without_deferring_stop(self):
        # Identical first reads. Only one device changes D506 in the last
        # D502..513 block before M12, the other changes it after the write.
        sent=[]
        for before in (False,True):
            d=self.dev=Device()
            send=d.sendall
            d.crossed=False
            d.switched=False
            def sendall(frame):
                request=struct.unpack_from('>BHH',frame,7)
                if before and d.crossed and request==(3,502,12):
                    d.switched=True
                send(frame)
                if request==(3,100,2):
                    d.crossed=-d.d[100]>MAX_SEGMENT_MM*self.task.k
            def travel(elapsed,running):
                d.d[100]=-round(elapsed*self.task.hz)
                curve=d.end is not None or d.switched
                d.d[506]=-self.task.curve_hz if curve else -self.task.hz
            d.sendall=sendall
            d._mapped_position=travel
            folder,info=self.trial()
            self.assertIn('直线指令持续超过',info['error'])
            self.assertTrue(info['stop_confirmed'] and info['mapping_restored'])
            trace=info['curve_trace']
            sent.append(trace['m12_s'])
            self.assertEqual(trace['cycles'],0)
            self.assertEqual(trace['first_stop_hz'],-self.task.curve_hz)
            self.assertEqual(trace['final_entry_s'] is not None,before)
            self.assertIn('已读到' if before else '不计作入弯',trace['summary'])
            with (folder/'samples.csv').open(encoding='utf-8-sig') as stream:
                last=[r for r in csv.DictReader(stream) if r['phase']=='运动'][-1]
            self.assertEqual(int(last['D506']),-self.task.hz)
            self.assertEqual(int(last['D506_late']),-self.task.curve_hz if before else -self.task.hz)
            self.assertLess(float(last['d506_time_s']),float(last['d506_late_time_s']))
            self.assertEqual(float(last['d506_late_time_s']),trace['last_motion_s'])
        self.assertEqual(sent[0],sent[1])

    def test_idle_reload_without_entry_signal_is_not_a_turn(self):
        d=self.dev
        def no_entry(elapsed,running):
            d.d[100]=-round(elapsed*self.task.hz)
            d.d[506]=-self.task.hz
        d._mapped_position=no_entry
        folder,info=self.trial()
        self.assertIn('直线指令持续超过',info['error'])
        self.assertTrue(info['stop_confirmed'] and info['mapping_restored'])
        trace=info['curve_trace']
        self.assertTrue(trace['stop_idle_setpoint'])
        self.assertEqual(trace['last_motion_hz'],-self.task.hz)
        self.assertEqual(trace['first_stop_hz'],-self.task.curve_hz)
        self.assertIsNone(trace['first_cycle'])
        self.assertIsNone(trace['final_entry_s'])
        self.assertEqual(trace['cycles'],0)
        with (folder/'samples.csv').open(encoding='utf-8-sig') as stream:
            self.assertTrue(all(r['X5']==r['X6']=='0' for r in csv.DictReader(stream)))

    def test_failed_backup_or_changed_preflight_prevents_any_write(self):
        with patch.object(console_rail,'write_json',side_effect=OSError("disk")):
            _,info=self.trial()
        self.assertIn("disk",info["error"])
        self.dev.d[510]=900
        _,info=self.trial()
        self.assertIn("变化",info["error"])
        self.assertFalse(self.dev.writes)

    def test_lost_ack_no_replay_no_start(self):
        d=self.dev
        recv=d.recv
        def fail(n):
            if len(d.frames)==3:raise TimeoutError()
            return recv(n)
        d.recv=fail
        _,info=self.trial()
        self.assertEqual(info["link_error"],"写入超时")
        self.assertIn("未确认恢复",info["error"])
        self.assertFalse(info["mapping_restored"])
        self.assertEqual(len(d.frames),3)
        self.assertNotIn(('M11',1),d.writes)
        self.assertTrue((self.root/info["backup"]).is_file())

    def test_incorrect_readback_prevents_further_writes(self):
        d=self.dev
        def tamper(dev):
            if len(dev.frames)==2:dev.d[512]=600
        d.hook=tamper
        _,info=self.trial()
        self.assertIn("D512",info["error"])
        self.assertFalse(info["mapping_verified"])
        self.assertEqual(len(d.frames),2)
        self.assertIsNone(d.started)
        self.assertEqual(d.d[512],600)

    def test_operator_stop_and_competing_change(self):
        for external in (False,True):
            self.dev=Device()
            self.stop.clear()
            def halt(dev):
                if dev.started and dev.t-dev.started>.6:
                    if external:dev.d[510]=745
                    self.stop.set()
            self.dev.hook=halt
            _,info=self.trial()
            self.assertTrue(info["stop_confirmed"])
            self.assertEqual(info["mapping_restored"],not external)
            self.assertEqual(self.dev.d[510],745 if external else 1050)
            self.assertEqual(self.dev.writes.count(('M11',1)),1)

    def test_failure_to_slow_at_entry(self):
        d=self.dev
        plc=d.plc()
        sample=plc.sample
        def trigger():
            row=sample()
            if d.started and d.end is None and d.t-d.started>.4:row['X6']=1
            return row
        plc.sample=trigger
        s=Session(plc,self.task)
        with self.assertRaisesRegex(RuntimeError,"弯道频率"):
            s.run()
        self.assertIn(("M12",1),d.writes)
        self.assertTrue(s.stopped)

    def test_missed_entry_with_continuous_straight_command(self):
        d=self.dev
        def miss(elapsed,running):
            # The completed segment's count is independent of later D504 restores.
            d.d[506]=-self.task.hz
            d.d[100]=-round(elapsed*self.task.hz)
        d._mapped_position=miss
        s=Session(d.plc(),self.task)
        with self.assertRaisesRegex(RuntimeError,"直线指令持续超过"):
            s.run()
        self.assertTrue(s.stopped)
        self.assertEqual(d.writes.count(('M11',1)),1)

    def test_restore_failure_cannot_be_reported_as_success(self):
        d=self.dev
        recv=d.recv
        def lose_restore(n):
            if len(d.frames)==5:raise TimeoutError()
            return recv(n)
        d.recv=lose_restore
        _,info=self.trial()
        self.assertTrue(info["stop_confirmed"])
        self.assertFalse(info["mapping_restored"])
        self.assertIn("未确认恢复",info["error"])
        self.assertEqual(len(d.frames),5)
        self.assertEqual(d.writes.count(('M11',1)),1)
