"""Four-zone control tests. The live path uses an in-memory PLC, never a socket."""
from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from rail_studio.calibration import NOMINAL
from rail_studio.console_rail import single_writer
from rail_studio.es3_sim import Simulator
from rail_studio.original_control import Session, Task, verify, ZONE_ADDRS
from rail_studio.zone_settings import KEYS, ZoneSettings, to_hz


class FakeDevice(Simulator):
    def __init__(self):
        super().__init__()
        self.d.update(dict.fromkeys((*ZONE_ADDRS, 506), 5249))
        self.frames = []
        self.closed = 0

    def sendall(self, frame):
        self.frames.append(frame)
        super().sendall(frame)

    def close(self):
        self.closed += 1


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.sim = FakeDevice()
        self.enterContext(patch("socket.create_connection", side_effect=AssertionError("no network")))
        self.enterContext(patch("rail_studio.zone_settings.connect", side_effect=self.sim.plc))
        self.device = self.reopen()
        self.files = self.root/"zone_settings"

    def reopen(self, k=NOMINAL):
        return ZoneSettings(k, live=True, root=self.root)

    def test_read_only_and_configuration_does_not_authorize_motion(self):
        d = self.device
        r = d.read()
        self.assertFalse(r.blocked)
        self.assertEqual(self.sim.closed, 1)
        self.assertEqual(set(f[7] for f in self.sim.frames), {1, 2, 3})
        self.assertFalse(self.files.exists())
        self.assertEqual(d.plan(["20"]*4).backup.target, (1050,)*4)
        with self.assertRaisesRegex(RuntimeError, "分区"):
            Session(self.sim.plc(), Task(100, 5)).run()
        self.assertFalse(self.sim.writes)

    def test_single_change_and_serialized_bytes(self):
        self.sim.d[500] = 3400
        self.sim.d[508] = 1234
        d = self.device
        d.read()
        updated = d.apply(d.plan(["", "", "20", ""]))
        self.assertEqual(updated.raw, (5249, 5249, 1050, 5249))
        writes = [f[7:] for f in self.sim.frames if f[7] not in (1, 2, 3)]
        self.assertEqual(writes, [bytes.fromhex("10 01fe 0002 04 041a 0000")])
        self.assertEqual([self.sim.d[k] for k in (500, 506, 508)], [3400, 5249, 1234])
        self.assertEqual(self.sim.writes, [("D510", 1050)])
        self.assertIsNone(self.sim.started)
        self.assertEqual(self.sim.closed, 2)

    def test_backup_before_transport_and_restore_after_restart(self):
        d = self.device
        self.sim.d.update({504: 1800, 510: 0, 512: 2600})
        original = d.read().raw
        send = self.sim.sendall
        def audit(frame):
            if frame[7] == 16:
                record = d.journal.load()
                self.assertEqual(record.original, original)
                self.assertFalse(record.verified)
            send(frame)
        self.sim.sendall = audit
        d.apply(d.plan(["20"]*4))
        self.assertEqual(self.sim.writes, [(key, 1050) for key in KEYS])
        self.assertTrue(d.journal.load().verified)
        verify(self.sim.plc().sample())
        d.apply(d.plan(["", "", "25", ""]))
        again = self.reopen(55)
        self.assertEqual(again.read().original, original)
        self.assertEqual(again.apply(again.plan(restore=True)).raw, original)
        self.assertEqual(len(list(self.files.glob("2*.json"))), 3)
        self.assertIsNone(self.sim.started)
        with self.assertRaisesRegex(RuntimeError, "分区"):
            verify(self.sim.plc().sample())

    def test_speed_limits(self):
        self.assertEqual(to_hz("20", 55), 1100)
        self.assertEqual(to_hz("50", NOMINAL), 2624)
        for v in ("50.001", "0", "1", "nan", "???"):
            with self.subTest(v=v), self.assertRaises(ValueError):
                to_hz(v, NOMINAL)
        for k in (44, 61, float("nan"), True):
            with self.assertRaises(ValueError):
                to_hz(20, k)
        with self.assertRaises(ValueError):
            to_hz(50, 60)
        for addr in ZONE_ADDRS:
            with self.assertRaises(ValueError):
                self.sim.plc().write(f"D{addr}", 5249)
        self.assertFalse(self.sim.writes)

    def test_stale_changed_or_forged_request(self):
        d = self.device
        with self.assertRaises(RuntimeError):
            d.plan(["20"]*4)
        r = d.read()
        for edits in ([""]*4, ["20"]):
            with self.assertRaises(ValueError):
                d.plan(edits)
        with self.assertRaises(ValueError):
            d.plan(restore=True)
        plan = d.plan(["20"]*4)
        with self.assertRaises(ValueError):
            d.apply(replace(plan, backup=replace(plan.backup, target=(5100,)*4)))
        with patch("rail_studio.zone_settings.time.monotonic", return_value=r.stamp+121):
            with self.assertRaises(RuntimeError):
                d.apply(plan)
        d.read()
        with self.assertRaises(ValueError):
            d.apply(plan)
        self.assertFalse(self.sim.writes)

    def test_interlocks_and_busy_status(self):
        d = self.device
        for regs, fields in [(self.sim.x, range(1, 7)),
                             (self.sim.m, [10, 11, 12, 13, 50, 51, 501]),
                             (self.sim.d, [200])]:
            for key in fields:
                with self.subTest(key=key):
                    regs[key] = 1
                    self.assertTrue(d.read().blocked)
                    with self.assertRaises(RuntimeError):
                        d.plan(["20"]*4)
                    regs[key] = 0
        self.sim.started = self.sim.t
        self.assertTrue(d.read().blocked)
        self.assertFalse(self.sim.writes)

    def test_external_changes_after_read(self):
        d = self.device
        for regs, key, value in [(self.sim.x, 2, 1), (self.sim.d, 100, 10),
                                 (self.sim.d, 512, 2222), (self.sim.m, 500, 1)]:
            old = regs.get(key, 0)
            d.read()
            regs[key] = value
            with self.assertRaises(RuntimeError):
                d.apply(d.plan(["20"]*4))
            regs[key] = old
        self.assertFalse(self.sim.writes)

    def test_backup_failure_and_lock(self):
        d = self.device
        d.read()
        with patch("rail_studio.zone_settings.write_json", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                d.apply(d.plan(["20"]*4))
        d.read()
        with single_writer(self.root), self.assertRaisesRegex(RuntimeError, "已有控制"):
            d.apply(d.plan(["20"]*4))
        self.assertFalse(self.sim.writes)

    def test_backup_damage_and_external_override(self):
        d = self.device
        d.read()
        d.apply(d.plan(["20"]*4))
        self.sim.d[510] = 1245
        d.read()
        with self.assertRaises(ValueError):
            d.plan(restore=True)
        path = self.files/d.journal.load().name
        data = json.loads(path.read_text("utf8"))
        data["original"]["D502"] = 5000
        path.write_text(json.dumps(data), encoding="utf8")
        self.assertTrue(d.read().blocked)
        with self.assertRaises(RuntimeError):
            d.plan(restore=True)
        self.assertEqual(len(self.sim.writes), 4)

    def test_interlock_during_write(self):
        d = self.device
        d.read()
        def alarm(s):
            if s.writes:
                s.x[2] = 1
        self.sim.hook = alarm
        with self.assertRaisesRegex(RuntimeError, "X2"):
            d.apply(d.plan(["20"]*4))
        self.assertEqual(self.sim.writes, [("D502", 1050)])
        self.assertIsNone(d.reading)

    def test_wrong_readback_halts_batch(self):
        d = self.device
        d.read()
        def overwrite(s):
            if len(s.writes) == 2:
                s.d[504] = 1900
        self.sim.hook = overwrite
        with self.assertRaisesRegex(RuntimeError, "实读 1900"):
            d.apply(d.plan(["20"]*4))
        self.assertEqual(len(self.sim.writes), 2)
        self.assertFalse(d.journal.load().verified)
        self.assertFalse(d.read().previous.matches(d.reading.raw))
        with self.assertRaises(ValueError):
            d.plan(restore=True)

    def test_lost_ack_does_not_retry_and_recovers_partial_after_reread(self):
        d = self.device
        d.read()
        original = self.sim.recv
        def lost(n):
            if len(self.sim.writes) == 2:
                self.sim.buf = b""
                return b""
            return original(n)
        self.sim.recv = lost
        with self.assertRaisesRegex(RuntimeError, "部分参数"):
            d.apply(d.plan(["20"]*4))
        self.assertEqual(self.sim.writes, [("D502", 1050), ("D504", 1050)])
        self.assertFalse(d.journal.load().verified)
        with self.assertRaises(RuntimeError):
            d.plan(restore=True)
        self.sim.recv = original
        d = self.reopen()
        self.assertEqual(d.read().raw, (1050, 1050, 5249, 5249))
        self.assertEqual(d.apply(d.plan(restore=True)).raw, (5249,)*4)
        self.assertEqual(len(self.sim.writes), 4)
