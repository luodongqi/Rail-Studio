import struct
import unittest
from rail_studio import rail


class FakePLC:
    def sendall(self, frame):
        tid, protocol, length, unit, func, address, count = struct.unpack(">HHHBBHH",frame)
        assert (protocol,length,func)==(0,6,3)
        words={100:0xfffe,101:0xffff,1000:0xfff6,1003:0xc120,1201:0x4120}
        self.data=struct.pack(">HHHBBB",tid,0,3+2*count,unit,3,2*count)
        self.data+=b"".join(struct.pack(">H",words.get(i,0)) for i in range(address,address+count))

    def recv(self,n):
        n=min(n,3)
        out,self.data=self.data[:n],self.data[n:]
        return out


class TestRail(unittest.TestCase):
    def test_snapshot(self):
        data=rail.snapshot(FakePLC(),1)[2]
        self.assertEqual([data[i] for i in (100,1000,1002,1200)],[-2,-10,-10.,10.])

    def test_trapezoid_and_triangle(self):
        self.assertEqual(rail.plan(6000,3,1,3000,10000,52.493),(6000,3000,3000,314958))
        self.assertEqual(rail.plan(-10,2,1,10,10),(-10,-10,10,None))

    def test_limits(self):
        for args in [(0,1,1,1,1),(10,1,1,10,10),(10,2,1,9,10),(10,2,1,10,9),
                     (0.01,2,1,10,10,1),(-5000,2,.5,10000,10000),
                     (2999.99,2,1,9999,10000,.0032)]:
            with self.assertRaises(ValueError):
                rail.plan(*args)
