"""No hardware: reproduce intermittent reads and delayed idle feedback in memory."""
import csv
import tempfile
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import patch

from rail_studio import diagnostics
from rail_studio.calibration_capture import count_segment
from rail_studio.console_rail import trial, single_writer
from rail_studio.es3_sim import Simulator
from rail_studio.original_control import Session, Task, check_stationary, idle
from rail_studio.plc_link import LinkError, open_socket, CONNECT_TIMEOUT


class Device(Simulator):
    def __init__(self):
        super().__init__()
        self.closed = False
        self.requests = []
        self.delays = {}

    def close(self):
        self.closed = True

    def sendall(self, packet):
        self.requests.append(packet[7])
        self.t += self.delays.get(len(self.requests), 0.)
        super().sendall(packet)


class LinkTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.net = self.enterContext(patch("socket.create_connection", side_effect=AssertionError))
        self.addCleanup(self.net.assert_not_called)

    def test_connect_failure_is_distinct_from_read_timeout(self):
        for exc, kind in [(TimeoutError(), "连接超时"), (ConnectionRefusedError(), "连接被拒绝"),
                          (OSError("unreachable"), "连接失败")]:
            with self.subTest(kind=kind), patch("socket.create_connection", side_effect=exc) as conn:
                with self.assertRaisesRegex(LinkError, kind):
                    open_socket()
                conn.assert_called_once_with(("192.168.1.5", 502), timeout=CONNECT_TIMEOUT)
        dev = Device()
        dev.recv = lambda n: (_ for _ in ()).throw(TimeoutError())
        stop=Event()
        with patch("rail_studio.console_rail.connect", side_effect=dev.plc) as conn, patch.object(stop,"wait",return_value=False):
            _, info = trial("check", Task(200, 10), stop, self.fail_if_data, self.root)
        self.assertEqual(info["link_error"], "读取超时")
        self.assertIn("D100", info["error"])
        self.assertEqual(conn.call_count,4)
        self.assertFalse(dev.writes)
        self.assertTrue(dev.closed)

    def fail_if_data(self, item):
        self.assertIn("issue", item)

    def test_connect_deadline_does_not_extend_control_timeout(self):
        with patch("socket.create_connection") as create:
            sock=open_socket()
            self.assertGreater(create.call_args.kwargs["timeout"],1)
            sock.settimeout.assert_called_once_with(.25)

    def test_retry_discards_slow_round_and_rechecks_from_scratch(self):
        first,second=Device(),Device()
        first.delays[1]=.212
        stop=Event()
        seen=[]
        with patch("rail_studio.console_rail.connect",side_effect=[first.plc(),second.plc()]), \
             patch.object(stop,"wait",return_value=False):
            _,info=trial("check",Task(200,10),stop,seen.append,self.root)
        self.assertFalse(info["error"])
        self.assertEqual(len(info["retries"]),1)
        self.assertEqual(len(seen),4)
        self.assertTrue(all(r["read_ms"]<100 for r in seen))
        self.assertTrue(first.closed and second.closed)
        self.assertFalse(first.writes or second.writes)

    def test_no_reconnect_on_interlock_or_control_timeout(self):
        for mode,alarm in [('check',1),('control',0)]:
            dev=Device()
            dev.x[2]=alarm
            dev.delays[1]=.215
            with patch("rail_studio.console_rail.connect",side_effect=dev.plc) as conn:
                _,info=trial(mode,Task(200,10),Event(),lambda _:None,self.root)
            conn.assert_called_once()
            self.assertTrue(info["error"])
            self.assertFalse(dev.writes)

    def test_delayed_read_is_not_reported_as_alarm_or_disconnect(self):
        dev = Device()
        dev.delays[8] = .217
        session = Session(dev.plc(), Task(200, 10))
        with self.assertRaisesRegex(RuntimeError, "229.0 ms.*100 ms.*X0–X6") as failure:
            session.run()
        self.assertNotIn("急停", str(failure.exception))
        self.assertEqual(len(dev.requests), 12)
        self.assertFalse(dev.writes)
        row = session.rows[-1]
        row.update(read_ms=100)
        check_stationary(row)
        row.update(read_ms=101, X2=1, SM460=1)
        with self.assertRaisesRegex(RuntimeError, "X2 急停.*SM460=1.*101.0 ms"):
            check_stationary(row)

    def test_diagnostic_reconnects_only_on_a_new_socket_and_never_writes(self):
        first, second = Device(), Device()
        first.drop = True
        second.delays[9] = .218
        stop = Event()
        seen = []
        def collect(item):
            seen.append(item)
            if len(seen) == 3:
                stop.set()
        with patch.object(diagnostics, "connect", side_effect=[first.plc(), second.plc()]) as conn, \
             patch.object(stop, "wait"):
            path = diagnostics.diagnose(stop, collect, self.root)
        self.assertEqual(conn.call_count, 2)
        self.assertTrue(first.closed and second.closed)
        self.assertFalse(first.writes or second.writes)
        self.assertEqual(set(first.requests + second.requests), {1, 2, 3})
        self.assertEqual([r["status"] for r in seen], ["读取中断", "超限", "正常"])
        with path.open(encoding="utf-8-sig", newline="") as stream:
            saved = list(csv.DictReader(stream))
        self.assertEqual(len(saved), 3)
        self.assertEqual(saved[1]["slow_read"], "M10–M51")

    def test_diagnostic_bounded_failures_and_lock(self):
        stop = Event()
        with patch.object(diagnostics, "connect", side_effect=LinkError("连接超时", "测试")) as conn, \
             patch.object(stop, "wait"):
            with single_writer(self.root), self.assertRaises(RuntimeError):
                diagnostics.diagnose(stop, self.fail, self.root)
            conn.assert_not_called()
            seen = []
            diagnostics.diagnose(stop, seen.append, self.root)
            self.assertEqual(len(seen), 4)
            self.assertEqual(conn.call_count, 4)

    def test_six_idle_samples_after_speed_feedback_reaches_zero(self):
        dev = Device()
        plc = dev.plc()
        original = plc.sample
        lag = 3
        def sample():
            nonlocal lag
            row = original()
            if dev.end is not None and idle(row) and lag:
                row.update(D1000=-1, D1200=-2.4765)
                lag -= 1
            return row
        plc.sample = sample
        session = Session(plc, Task(-200, 10))
        session.run()
        rows = [r for r in session.rows if not r["phase"].startswith("恢复")]
        self.assertTrue(session.stopped)
        self.assertEqual(dev.writes.count(("M11", 1)), 1)
        self.assertTrue(all(idle(r) for r in rows[-6:]))
        self.assertFalse(idle(rows[-7]))
        self.assertEqual(rows[-7]["D100"], rows[-1]["D100"])
        self.assertEqual(count_segment(rows, -1, "test", True).end, dev.d[100])
        with self.assertRaisesRegex(ValueError, "终点未确认静止"):
            count_segment(rows[:-1], -1, "short", True)

    def test_read_timeout_during_motion_does_not_replay_start(self):
        dev = Device()
        original = dev.recv
        def recv(n):
            if dev.started is not None and dev.end is None and dev.t-dev.started > .3:
                raise TimeoutError()
            return original(n)
        dev.recv = recv
        with patch("rail_studio.console_rail.connect", return_value=dev.plc()) as conn:
            _, info = trial("control", Task(-200, 10), Event(), lambda r: None, self.root)
        conn.assert_called_once()
        self.assertEqual(dev.writes.count(("M11", 1)), 1)
        self.assertIn(("M12", 1), dev.writes)
        self.assertEqual(info["link_error"], "读取超时")
        self.assertTrue(info["stop_confirmed"])
