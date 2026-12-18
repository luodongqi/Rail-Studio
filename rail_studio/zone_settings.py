"""Stationary four-zone setup. Separate from the single-segment motion controller."""
import hashlib
import json
import math
import re
import struct
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from rail_studio.calibration import check_k, write_json
from rail_studio.console_rail import ROOT, single_writer
from rail_studio.es3_sim import Simulator
from rail_studio.limits import TRIAL_HZ, TRIAL_MM_S, NOMINAL, hz_check
from rail_studio.original_control import (
    IP, ZONE_ADDRS, check_feedback, check_stationary, connect,
)

KEYS = tuple(f"D{addr}" for addr in ZONE_ADDRS)
NAMES = ("弯道速度", "弯后速度", "A 变速", "B 变速")
DEVICE = f"DVP32ES3@{IP}:502/1"
# Upper bound for a *previously read* static setting on this installation.
# It is never used as a limit for new setpoints or motion commands.
ORIGINAL_MAX_HZ = 5249
READ_VALID_S = 120


def to_hz(value, k):
    """Same quantization and upper bounds as Task.hz."""
    check_k(k)
    try:
        v = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("请输入速度，单位 mm/s") from exc
    if not math.isfinite(v) or not 0 < v <= TRIAL_MM_S:
        raise ValueError(f"新设速度须大于 0 且不超过 {TRIAL_MM_S} mm/s")
    hz = min(round(v*k), math.floor(TRIAL_MM_S*k))
    if not 201 <= hz <= TRIAL_HZ:
        raise ValueError(f"换算为 {hz} Hz，须在 201–{TRIAL_HZ} Hz 内")
    return hz


def _check_raw(raw):
    if (len(raw) != len(KEYS) or any(type(v) is not int or not 0 <= v <= ORIGINAL_MAX_HZ
                                    for v in raw) or raw[0] < 201):
        raise ValueError("原值超出本机备份恢复范围，请核对现场参数")


def _steps(before, target):
    """One FC16 per changed double word. D506 through D509 must be skipped."""
    expected = list(before)
    for i, addr in enumerate(ZONE_ADDRS):
        if before[i] != target[i]:
            expected[i] = target[i]
            yield addr, target[i], tuple(expected)


@dataclass(frozen=True)
class Backup:
    name: str
    original: tuple
    before: tuple
    target: tuple
    verified: bool = False

    def matches(self, raw):
        if self.verified:
            return raw == self.target
        # A lost acknowledgement can leave a prefix of the changes applied.
        return raw == self.before or any(raw == after for _, _, after in _steps(self.before, self.target))


class Journal:
    """A dated pre-write snapshot and a pointer to the last operation. Demo stays in memory."""
    def __init__(self, folder):
        self.folder = folder
        self.memory = None

    def load(self):
        if self.folder is None:
            return self.memory
        try:
            raw = (self.folder/"latest.json").read_bytes()
        except FileNotFoundError:
            return None
        try:
            pointer = json.loads(raw)
            name = pointer["name"]
            if not re.fullmatch(r"\d{8}_\d{6}_[a-f0-9]{12}\.json", name):
                raise ValueError
            data = (self.folder/name).read_bytes()
            if hashlib.sha256(data).hexdigest() != pointer["sha256"]:
                raise ValueError
            record = json.loads(data)
            if (record["device"] != DEVICE or record["version"] != 1 or
                    type(pointer["verified"]) is not bool):
                raise ValueError
            groups = []
            for field in ("original", "before", "target"):
                values = record[field]
                if set(values) != set(KEYS):
                    raise ValueError
                group = tuple(values[key] for key in KEYS)
                _check_raw(group)
                groups.append(group)
            return Backup(name, *groups, pointer["verified"])
        except (OSError, ValueError, KeyError, TypeError, RecursionError) as exc:
            raise ValueError("备份校验失败，请核对 runs/zone_settings 中的记录") from exc

    def save(self, change, verified=False):
        b = change.backup
        saved = Backup(b.name, b.original, b.before, b.target, verified)
        if self.folder is None:
            self.memory = saved
            return
        path = self.folder/b.name
        if not verified:
            write_json(path, dict(version=1, device=DEVICE, k=change.k, restore=change.restore,
                                  time=datetime.now().astimezone().isoformat(), d100=change.reading.position,
                                  original=dict(zip(KEYS, b.original)), before=dict(zip(KEYS, b.before)),
                                  target=dict(zip(KEYS, b.target))))
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        write_json(self.folder/"latest.json", dict(name=b.name, sha256=digest, verified=verified))
        if self.load() != saved:
            raise RuntimeError("备份回读不一致")


@dataclass(frozen=True)
class Reading:
    raw: tuple
    position: int
    reverse: int
    stamp: float
    previous: Backup | None
    blocked: str = ""

    @property
    def original(self):
        if self.previous and self.previous.matches(self.raw):
            return self.previous.original
        return self.raw


@dataclass(frozen=True)
class Change:
    reading: Reading
    backup: Backup
    k: float
    restore: bool


def _values(row):
    return tuple(row[key] for key in KEYS)


def _check_row(row, position, reverse, expected):
    # Unlike a start request, a setup request must be able to lower a high
    # stationary setpoint. Keep the interlocks and feedback checks in force.
    check_stationary(row)
    check_feedback(row)
    hz_check(row["D506"], NOMINAL)
    if row["D0"] != 3 or row["D1002"] or row["D2000"]:
        raise RuntimeError("设备状态或速度反馈未确认静止")
    if (row["D100"], row["M500"]) != (position, reverse):
        raise RuntimeError("位置或方向发生变化")
    actual = _values(row)
    _check_raw(actual)
    if actual != expected:
        raise RuntimeError("分区回读不符或参数被外部修改：" + "、".join(
            f"{key} 期望 {want} 实读 {got} Hz" for key, want, got in zip(KEYS, expected, actual)
            if want != got))


def _stable(plc, position, reverse, expected, first=None):
    for i in range(4):
        if i:
            plc.sleep(.08)
        row = first if i == 0 and first is not None else plc.sample()
        _check_row(row, position, reverse, expected)
    return row


class ZoneSettings:
    """One dialog, one source. Only apply() can write, after an explicit read."""
    def __init__(self, k, *, live=False, root=ROOT):
        self.k = check_k(k)
        self.root = Path(root)
        self.live = live
        self.journal = Journal(self.root/"zone_settings" if live else None)
        self.sim = None
        if not live:
            self.sim = Simulator()
            self.sim.d.update(dict.fromkeys((*ZONE_ADDRS, 506), ORIGINAL_MAX_HZ))
        self.reading = None
        self._pending = None

    @contextmanager
    def _device(self):
        if not self.live:
            yield self.sim.plc()
            return
        with single_writer(self.root):
            plc = connect()
            try:
                yield plc
            finally:
                plc.s.close()

    def read(self):
        self.reading = None
        self._pending = None
        with self._device() as plc:
            first = plc.sample()
            raw, pos, rev = _values(first), first["D100"], first["M500"]
            previous = None
            reason = ""
            try:
                previous = self.journal.load()
                _stable(plc, pos, rev, raw, first)
            except (RuntimeError, ValueError, OSError) as exc:
                reason = str(exc)
            self.reading = Reading(raw, pos, rev, time.monotonic(), previous, reason)
        return self.reading

    def _ready(self):
        r = self.reading
        if r is None or time.monotonic()-r.stamp > READ_VALID_S:
            raise RuntimeError("请重新读取分区速度")
        if r.blocked:
            raise RuntimeError(r.blocked)
        return r

    def plan(self, edits=None, *, restore=False):
        self._pending = None
        r = self._ready()
        if restore:
            target = r.original
        else:
            if not edits or len(edits) != len(KEYS):
                raise ValueError("请核对四个分区")
            target = tuple(to_hz(v, self.k) if v.strip() else old for v, old in zip(edits, r.raw))
        if target == r.raw:
            raise ValueError("没有需要写入的变化")
        name = datetime.now().strftime("%Y%m%d_%H%M%S_")+uuid4().hex[:12]+".json"
        self._pending = Change(r, Backup(name, r.original, r.raw, target), self.k, restore)
        return self._pending

    def apply(self, change):
        r = self._ready()
        if change is not self._pending or change is None:
            raise ValueError("请重新确认本次设置")
        self._pending = None
        b = change.backup
        if (change.reading is not r or change.k != self.k or b.original != r.original
                or b.before != r.raw or b.before == b.target):
            raise ValueError("操作与当前读取不匹配，请重新读取")
        _check_raw(b.target)
        if change.restore:
            if b.target != r.original:
                raise ValueError("仅允许按本次备份原值恢复")
        elif any(not 201 <= hz <= min(TRIAL_HZ, math.floor(self.k*TRIAL_MM_S))
                 for _, hz, _ in _steps(b.before, b.target)):
            raise ValueError("禁止写入超出调试范围的新速度")
        self.reading = None
        attempted = []
        with self._device() as plc:
            if self.journal.load() != r.previous:
                raise RuntimeError("备份已更新，请重新读取")
            _stable(plc, r.position, r.reverse, r.raw)
            self.journal.save(change)
            expected = r.raw
            try:
                for addr, hz, after in _steps(b.before, b.target):
                    _check_row(plc.sample(), r.position, r.reverse, expected)
                    attempted.append(f"D{addr}")
                    pdu = struct.pack(">BHHBHH", 16, addr, 2, 4, hz, 0)
                    plc._exchange_write(pdu, pdu[:5])
                    _check_row(plc.sample(), r.position, r.reverse, after)
                    expected = after
                _stable(plc, r.position, r.reverse, b.target)
                self.journal.save(change, verified=True)
            except Exception as exc:
                if not attempted:
                    raise
                raise RuntimeError(f"已尝试 {'、'.join(attempted)}，部分参数可能已改变。"
                                   f"停止后续写入，请重新读取并核对现场。{exc}") from exc
            self.reading = Reading(expected, r.position, r.reverse, time.monotonic(), self.journal.load())
        return self.reading
