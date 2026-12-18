import unittest,struct,tempfile,csv
from pathlib import Path
from unittest.mock import patch
from rail_studio import remote
from rail_studio.experiment import demo,Move,record,enrich,bits

class Mock:
    def __init__(self,frames):
        self.frames=iter(frames)
        self.sent=[]
    def sendall(self,b):
        self.sent.append(b)
        if b[7]==3:
            payload=next(self.frames)
            self.buf=struct.pack(">HHHBBB",31,0,23,1,3,20)+payload
        else:
            self.buf=struct.pack(">HHH",32,0,6)+b[6:12]
    def recv(self,n):
        d,self.buf=self.buf[:n],self.buf[n:]
        return d


def frame(state,seq=0,flags=15):
    return struct.pack(">4s8H",b"RAIL",1,state,seq,0,flags,0,10000 if state==3 else 0,0)


class TestExperiment(unittest.TestCase):
    def setUp(self):
        self.move=Move(-1000,10,1,200,200,52.493)
        self.rows=list(demo(self.move,.05))
    def test_report(self):
        with tempfile.TemporaryDirectory() as d:
            folder=record(iter(self.rows),"demo",52.493,.05,"test",Path(d))
            with (folder/"events.csv").open(encoding="utf-8-sig") as f:
                events=list(csv.DictReader(f))
            self.assertEqual(len(events),16)
            self.assertEqual(self.rows[-1]["D100"],-52493)
            self.assertEqual(self.rows[-1]["position_mm"],-1000)
            self.assertIsNone(self.rows[10]["pulse_speed"])
            self.assertNotIn("@ROWS@",(folder/"index.html").read_text(encoding="utf8"))
    def test_lockout(self):
        for f in [bytes(20),frame(1,flags=7),frame(5),frame(2)]:
            s=Mock([f])
            with self.assertRaises(RuntimeError):
                list(remote.execute(s,self.move,self.rows))
            self.assertEqual([b[7] for b in s.sent],[3])
    def test_estop(self):
        s=Mock([frame(1)])
        self.rows[0]["X2"]=1
        with self.assertRaises(RuntimeError):
            list(remote.execute(s,self.move,self.rows))
        self.assertEqual(len(s.sent),1)
    @patch("rail_studio.remote.secrets.randbelow",return_value=41)
    def test_done(self,_):
        s=Mock([frame(1),frame(2,42),frame(3,42)])
        result=list(remote.execute(s,self.move,self.rows))
        self.assertEqual(result[-1]["elapsed_ms"],10000)
        self.assertEqual([b[7] for b in s.sent],[3,16,3,16,3])
        self.assertEqual(struct.unpack(">HH",s.sent[1][17:21]),remote.words(-52493))
    def test_rejection_timeout(self):
        for f,exc in [(frame(4),RuntimeError),(frame(1),TimeoutError)]:
            s=Mock([frame(1),f])
            with self.assertRaises(exc):
                list(remote.execute(s,self.move,self.rows,iter([0,.6]).__next__))
            self.assertEqual([b[7] for b in s.sent],[3,16,3])
    def test_disconnect(self):
        s=Mock([frame(1)])
        original=s.recv
        s.recv=lambda n: original(n) if len(s.sent)==1 else b""
        with self.assertRaises(ConnectionError):
            list(remote.execute(s,self.move,self.rows))
        self.assertEqual(len(s.sent),2)
