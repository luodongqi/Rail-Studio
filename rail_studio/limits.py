"""All speeds in mm/s. Source constants only; no configuration overrides."""
from math import isfinite, floor
from typing import Final
from dataclasses import dataclass

MAX_MM_S: Final = 3000
MAX_CURVE_MM_S: Final = 200
# The available uninterrupted travel excludes braking reserve and zone switches.
MAX_SEGMENT_MM: Final = 3626
# The installed PLC computes D2002 from D506 using 157479 Hz = 3000 mm/s.
PLC_MAX_HZ: Final = 157479
NOMINAL: Final = PLC_MAX_HZ / MAX_MM_S
PLC_CURVE_HZ: Final = floor(MAX_CURVE_MM_S*NOMINAL)
MIN_HZ: Final = 201
# Higher calibration presets stay locked until field validation.
CALIBRATION_SPEEDS: Final = (20, 40, 60, 80, 100)
CALIBRATION_ENABLED: Final = (20, 40)
# Persistent zone settings and ordinary single-segment preflight.
TRIAL_MM_S: Final = 50
TRIAL_HZ: Final = 2625
TRIAL_DISTANCE_MM: Final = 1000
MIN_K: Final = 45
MAX_K: Final = 60
PAIRS = ("距离 + 时间", "距离 + 速度", "速度 + 时间")
DISTANCE = {"mm":1, "cm":10, "m":1000}
SPEED = {"mm/s":1, "cm/s":10, "m/s":1000}
TIME = {"秒":1, "分":60, "时":3600}


def speed_check(value):
    if not isfinite(value) or abs(value)>MAX_MM_S:
        raise ValueError("速度无效或超过固定上限 3 m/s（3000 mm/s），正反向均拒绝")
    return value


def max_command_hz(k):
    if not isfinite(k) or not MIN_K<=k<=MAX_K:
        raise ValueError("标定系数须在 45–60 pulse/mm 内")
    return min(PLC_MAX_HZ, floor(MAX_MM_S*k))


def hz_check(hz,k):
    limit=max_command_hz(k)
    if not isfinite(hz) or abs(hz)>limit:
        raise ValueError(f"频率超出本段上限 {limit} Hz，请核对系数与 PLC 速度换算")


def segment_speed(mm,seconds):
    # Do not introduce a one-ULP overspeed by inverting 3626 / 3000 twice.
    if seconds == abs(mm)/MAX_MM_S:
        return MAX_MM_S
    return speed_check(abs(mm)/seconds)


@dataclass(frozen=True)
class Motion:
    mm:float
    seconds:float
    speed:float


def solve(pair,distance,seconds,speed,distance_unit='mm',speed_unit='mm/s',reverse=False,time_unit='秒'):
    if pair not in PAIRS or distance_unit not in DISTANCE or speed_unit not in SPEED or time_unit not in TIME:
        raise ValueError("无效的输入方式或单位")
    def val(s):
        try:x=float(s)
        except (TypeError,ValueError,OverflowError):raise ValueError("请输入有效数字") from None
        if not isfinite(x) or x<=0:raise ValueError("输入须为正数，方向请单独选择")
        return x
    if pair!=PAIRS[2]:d=val(distance)*DISTANCE[distance_unit]
    if pair!=PAIRS[1]:t=val(seconds)*TIME[time_unit]
    if pair!=PAIRS[0]:v=speed_check(val(speed)*SPEED[speed_unit])
    if pair==PAIRS[0]:v=segment_speed(d,t)
    elif pair==PAIRS[1]:t=d/v
    else:d=v*t
    if not all(isfinite(x) and x>0 for x in (d,t,v)):
        raise ValueError("换算结果超出数值范围")
    return Motion(-d if reverse else d,t,v)
