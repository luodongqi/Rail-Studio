import unittest
from rail_studio.calibrate import evaluate


def row(kind,p,s,t="",valid="是"):
    return dict(用途=kind,起始脉冲=100,结束脉冲=100+p,实测位移mm=s,目标位移mm=t,期间无清零或溢出=valid)


class TestCalibration(unittest.TestCase):
    def test_independent(self):
        k,tests=evaluate([row("标定",50000,1000),row("验收",-50000,-1010,-1000)])
        self.assertEqual(k,50)
        self.assertEqual(tests,[(3,-1000,-10,-10)])

    def test_invalid(self):
        for sample in [row("标定",1,-1),row("标定",1,1,valid="否"),row("验收",1,1,1)]:
            with self.assertRaises(ValueError):
                evaluate([sample])
