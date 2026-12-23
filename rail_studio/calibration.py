"""Pulse calibration data, independent checks and per-user storage. No device I/O."""
import csv
import json
import math
import os
import re
import tempfile
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from rail_studio.calibrate import evaluate
from rail_studio.limits import MIN_K, MAX_K, NOMINAL

MANUAL = "手动录入"
WATCH = "现场只读"
CONTROL = "现场单段"
SOURCES = (MANUAL, WATCH, CONTROL)


def number(value):
    return type(value) in (int, float) and math.isfinite(value)


def check_k(k):
    if not number(k) or not MIN_K <= k <= MAX_K:
        value = f"当前为 {k:.6g} pulse/mm，" if number(k) else ""
        raise ValueError(f"{value}系数须在 {MIN_K}–{MAX_K} pulse/mm 内，请核对单位、脉冲和读数")
    return k


@dataclass(frozen=True)
class Sample:
    source: str
    start: int                # Effective origin, zero after an automatic reset.
    end: int
    first_mm: float
    last_mm: float
    target_mm: float | None = None  # Signed, validation only.
    before_reset: int | None = None
    run: str = ""
    goal_mm: float | None = None   # Absolute instrument reading, also kept for calibration.

    def __post_init__(self):
        if self.source not in SOURCES or not isinstance(self.run, str):
            raise ValueError("采集来源无效")
        counts = [self.start, self.end]
        if self.before_reset is not None:
            counts.append(self.before_reset)
            if self.start != 0:
                raise ValueError("自动清零后起始脉冲必须为零")
        if any(type(p) is not int or not -(2**31) <= p < 2**31 for p in counts):
            raise ValueError("D100 必须为有符号 32 位整数")
        if not 0 < abs(self.pulses) < 2**31:
            raise ValueError("脉冲变化为零或疑似计数溢出")
        if not all(number(v) for v in (self.first_mm, self.last_mm)) or not 0 < self.distance < math.inf:
            raise ValueError("请输入两个不同的有限读数，单位为 mm")
        if self.goal_mm is not None:
            if not number(self.goal_mm) or (self.goal_mm-self.first_mm)*(self.last_mm-self.first_mm) <= 0:
                raise ValueError("实测读数变化与目标方向不符")
        if self.target_mm is not None:
            if not number(self.target_mm) or self.target_mm * self.pulses <= 0:
                raise ValueError("验收目标须非零且方向与脉冲一致")
            if self.goal_mm is not None and not math.isclose(abs(self.target_mm), abs(self.goal_mm-self.first_mm)):
                raise ValueError("目标位置与验收位移不符")
        else:
            check_k(self.pulses / self.mm)

    @property
    def pulses(self):
        return self.end - self.start

    @property
    def distance(self):
        return abs(self.last_mm - self.first_mm)

    @property
    def mm(self):
        # A rangefinder at the opposite end reads decreasing distances.
        return math.copysign(self.distance, self.pulses)

    def prediction(self, k):
        # Older records lack the planned instrument position.
        goal = self.goal_mm if self.goal_mm is not None else self.last_mm
        return self.first_mm + math.copysign(self.pulses/k, goal-self.first_mm)

    def row(self):
        return {"用途": "标定" if self.target_mm is None else "验收",
                "起始脉冲": self.start, "结束脉冲": self.end, "实测位移mm": self.mm,
                "目标位移mm": "" if self.target_mm is None else self.target_mm,
                "期间无清零或溢出": "是", "备注": self.source,
                "起点读数mm": self.first_mm, "终点读数mm": self.last_mm,
                "自动启动前D100": "" if self.before_reset is None else self.before_reset,
                "记录": self.run, "目标位置mm": "" if self.goal_mm is None else self.goal_mm}


class Result:
    """Only calibration rows determine k. Check both motion and scale on fresh rows."""
    def __init__(self, samples, tolerance=10.0, *, fixed_k=None):
        if not number(tolerance) or tolerance <= 0:
            raise ValueError("验收容差须为有限正数，单位为 mm")
        self.tolerance = tolerance
        self.samples = tuple(samples)
        self.fit = [s for s in self.samples if s.target_mm is None]
        self.tests = [s for s in self.samples if s.target_mm is not None]
        if fixed_k is not None:
            check_k(fixed_k)
            if self.fit or not self.tests:
                raise ValueError("固定系数验证只能包含验收数据")
        elif not self.fit or self.fit + self.tests != list(self.samples):
            raise ValueError("先采集标定数据，再独立验收")
        if len({s.source for s in self.samples}) != 1:
            raise ValueError("不同来源不能混用")
        runs = [s.run for s in self.samples if s.run]
        if len(set(runs)) != len(runs):
            raise ValueError("每次运动只能使用一次")
        self.source = self.samples[0].source
        k, checks = evaluate((s.row() for s in self.samples), fixed_k=fixed_k)
        self.k = check_k(k)
        self.max_error = max((abs(row[2]) for row in checks), default=None)
        self.mean_error = sum(abs(row[2]) for row in checks)/len(checks) if checks else None
        self.max_residual = max((abs(row[3]) for row in checks), default=None)
        self.mean_residual = sum(abs(row[3]) for row in checks)/len(checks) if checks else None
        self.passed = bool(checks) and max(self.max_error, self.max_residual) <= tolerance
        self.forward, self.reverse = [
            evaluate(s.row() for s in group)[0] if group else None
            for group in ([s for s in self.fit if s.pulses > 0],
                          [s for s in self.fit if s.pulses < 0])]
        self.warnings = []
        if self.forward and self.reverse and abs(self.forward-self.reverse) > self.k*.01:
            self.warnings.append("正反向系数相差超过 1%")
        for i, s in enumerate(self.fit, 1):
            if abs(s.pulses/s.mm - self.k) > self.k*.01:
                self.warnings.append(f"第 {i} 次系数偏离拟合值超过 1%")

    def export(self, path):
        with Path(path).open("w", encoding="utf-8-sig", newline="") as f:
            for i, s in enumerate(self.samples):
                row = s.row()
                row.update({"拟合系数pulse/mm": self.k if self.fit else "",
                            "固定系数pulse/mm": "" if self.fit else self.k,
                            "预测位置mm": s.prediction(self.k),
                            "实测位置减预测mm": s.last_mm - s.prediction(self.k),
                            "实测位置减目标mm": "" if s.goal_mm is None else s.last_mm - s.goal_mm,
                            "估算位移mm": s.pulses/self.k,
                            "实测减估算mm": s.mm - s.pulses/self.k,
                            "实测减目标mm": "" if s.target_mm is None else s.mm - s.target_mm,
                            "验收容差mm": self.tolerance,
                            "整组结论": "未验收" if not self.tests else "通过" if self.passed else "超差"})
                if not i:
                    writer = csv.DictWriter(f, fieldnames=list(row))
                    writer.writeheader()
                writer.writerow(row)


@dataclass(frozen=True)
class Active:
    k: float = NOMINAL
    key: str = ""
    date: str = ""
    warning: str = ""

    @property
    def label(self):
        if self.warning:
            return self.warning
        return "已校准 · " + self.date if self.key else "程序默认值 · 未校准"


def write_json(path, data):
    """Publish a complete file or leave the previous one intact."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = tempfile.NamedTemporaryFile(dir=path.parent, delete=False, encoding="utf-8", mode="w")
    try:
        with tmp:
            json.dump(data, tmp, ensure_ascii=False, allow_nan=False, indent=2)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


class Store:
    """Settings point to one immutable measurement record, or the program default."""
    def __init__(self, root=None):
        if root is None:
            root = Path(os.environ.get("LOCALAPPDATA") or Path.home()/".local"/"share")/"RailStudio"
        self.root = Path(root)
        self.settings = self.root/"settings.json"
        self.history = self.root/"calibration_history"

    def keys(self):
        if not self.history.exists():
            return []
        return sorted((p.stem for p in self.history.iterdir() if p.suffix == ".json"), reverse=True)

    def read(self, key):
        if not isinstance(key, str) or not re.fullmatch(r"\d{8}_\d{6}_[0-9a-f]{12}", key):
            raise ValueError("记录编号无效")
        try:
            data = json.loads((self.history/(key+".json")).read_text(encoding="utf-8"))
            if data["version"] != 1 or data["key"] != key:
                raise ValueError("记录版本或编号不匹配")
            date = datetime.fromisoformat(data["date"])
            result = Result([Sample(**s) for s in data["samples"]], data["tolerance"])
            if (not result.passed or
                    not math.isclose(check_k(data["k"]), result.k, rel_tol=1e-12)):
                raise ValueError("校准值无法通过复算")
            return Active(result.k, key, date.strftime("%Y-%m-%d %H:%M:%S")), result
        except (ValueError, TypeError, KeyError, OverflowError, RecursionError) as exc:
            raise ValueError("校准记录无效，请核对原始数据") from exc

    def load(self):
        try:
            try:
                raw = self.settings.read_text(encoding="utf-8")
            except FileNotFoundError:
                return Active()
            data = json.loads(raw)
            if data["version"] != 1:
                raise ValueError("未知设置版本")
            return Active() if data["active"] == "" else self.read(data["active"])[0]
        except (ValueError, TypeError, KeyError, OSError, OverflowError, RecursionError):
            return Active(warning="配置异常，已回退默认值。请恢复默认或选择有效历史记录。")

    def activate(self, key=""):
        active = self.read(key)[0] if key else Active()
        write_json(self.settings, {"version": 1, "active": key})
        return active

    def save(self, result):
        if not result.fit or not result.passed:
            raise ValueError("只可应用验收通过的实测数据")
        now = datetime.now().astimezone()
        key = now.strftime("%Y%m%d_%H%M%S_") + uuid4().hex[:12]
        write_json(self.history/(key+".json"),
                   dict(version=1, key=key, date=now.isoformat(timespec="seconds"),
                        k=result.k, tolerance=result.tolerance,
                        samples=[asdict(s) for s in result.samples]))
        return self.activate(key)
