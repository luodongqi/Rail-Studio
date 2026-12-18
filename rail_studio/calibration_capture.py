"""Capture one stationary-to-stationary interval for the Qt calibration wizard."""
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from rail_studio.calibration import CONTROL, WATCH, DEMO
from rail_studio.console_rail import ROOT, trial, single_writer
from rail_studio.es3_sim import Simulator
from rail_studio.limits import TRIAL_HZ
from rail_studio.original_control import PERIOD, STABLE_SAMPLES, Session, connect, idle, interlocks, stable_count
from rail_studio.plc_link import READ_LIMIT_MS, delay_reason


@dataclass(frozen=True)
class Counts:
    start: int
    end: int
    before_reset: int | None
    run: str


def count_segment(rows, sign, run, require_auto=False):
    """Reject ambiguous sequences, including a second start or a stop-time reset."""
    if len(rows) < 11 or sign not in (-1, 1):
        raise ValueError("采样不足或方向无效")
    before = rows[0]["D100"]
    if any(not idle(r) or r["D100"] != before for r in rows[:4]):
        raise ValueError("起点未稳定，请在静止时重新采集")
    end = rows[-1]["D100"]
    if any(not idle(r) or r["D100"] != end for r in rows[-STABLE_SAMPLES:]):
        raise ValueError("终点未确认静止")
    origin = before
    last = before
    auto = moved = ended = stale = False
    for i, r in enumerate(rows):
        if interlocks(r):
            raise ValueError("联锁或复位触发，本段无效："+"、".join(interlocks(r)))
        if r["read_ms"] > READ_LIMIT_MS:
            raise ValueError(delay_reason(r)+"，本段无效")
        if not i:
            continue
        dt = r["t_s"] - rows[i-1]["t_s"]
        if not 0 < dt <= .20:
            raise ValueError("采集间断，请重新测量")
        p = r["D100"]
        active = r["D202"] == 10 and r["M21"]
        # In the original automatic POU, D100 resets at start. The status bits
        # are read later and may lead the position by one sample.
        if active and not auto:
            if moved:
                raise ValueError("计数变化后又出现自动启动，请重测")
            origin = last = 0
            auto = True
            if before and p == before:
                stale = True
                continue
        if active and (ended or r["D506"] * sign <= 0 or abs(r["D506"]) > TRIAL_HZ):
            raise ValueError("多次启动、指令方向或频率异常")
        if auto and not active:
            ended = True
        if stale and p == before:
            raise ValueError("自动启动后未确认计数刷新")
        limit = TRIAL_HZ*(dt + (.12 if stale else .04)) + 5
        stale = False
        step = (p-last)*sign
        if step < 0 or step > limit or (p == 0 and last != 0):
            raise ValueError("脉冲方向不符、突跳、清零或溢出，请重测")
        moved |= step > 0
        last = p
    if not moved or (require_auto and not auto):
        raise ValueError("未确认有效运动")
    return Counts(origin, end, before if auto else None, run)


def observe(plc, sign, stop, notify):
    """Read only. Wait for the operator to perform one move on the original HMI."""
    rows = []
    deadline = plc.clock() + 300
    moved = False
    stable = 0
    while plc.clock() < deadline:
        if stop.is_set():
            raise RuntimeError("已取消采集，不会停止电机")
        tick = plc.clock()
        row = plc.sample()
        rows.append(row)
        if len(rows) <= 4:
            if not idle(row) or row["D100"] != rows[0]["D100"]:
                raise ValueError("请先停稳，再开始采集")
            phase = "核对起点" if len(rows) < 4 else "起点已锁定，请用触摸屏运行一段"
        else:
            moved |= row["D100"] != rows[0]["D100"] or bool(row["M21"] and row["D202"] == 10)
            if moved:
                stable = stable_count(row, rows[-2]["D100"], stable)
            phase = "正在采集，请用触摸屏停车" if moved else "起点已锁定，请用触摸屏运行一段"
        notify(dict(row, phase=phase))
        if interlocks(row):
            raise ValueError("联锁或复位触发，已中止记录："+"、".join(interlocks(row)))
        if row["read_ms"] > READ_LIMIT_MS:
            raise ValueError(delay_reason(row)+"，已中止记录")
        if stable >= STABLE_SAMPLES:
            return count_segment(rows, sign, uuid4().hex)
        plc.sleep(max(0, PERIOD - (plc.clock()-tick)))
    raise RuntimeError("采集超过 5 分钟，请核对现场状态")


def capture(source, task, sign, stop, notify, root=ROOT):
    if source in (DEMO, CONTROL):
        task.check_calibration()
    if source == WATCH:
        with single_writer(Path(root)):
            plc = connect()
            try:
                return observe(plc, sign, stop, notify)
            finally:
                plc.s.close()
    if source == DEMO:
        session = Session(Simulator().plc(), task, stop)
        session.run()
        rows, run = session.rows, uuid4().hex
    elif source == CONTROL:
        rows = []
        def collect(row):
            if "D100" in row:
                rows.append(row)
            notify(row)
        folder, info = trial("control", task, stop, collect, root=root)
        if info["error"] or not info["stop_confirmed"] or not info["result"]:
            raise RuntimeError(info["error"] or "未确认完整运动，请立即核对现场状态")
        run = folder.name
    else:
        raise ValueError("未知采集方式")
    # Parameter restoration happens after the final stable position.
    motion = [r for r in rows if r["phase"] not in ("恢复前", "恢复后")]
    if rows[-1]["D100"] != motion[-1]["D100"]:
        raise ValueError("停车后计数发生变化，请重测")
    return count_segment(motion, sign, run, require_auto=True)
