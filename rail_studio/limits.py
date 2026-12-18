"""All speeds in mm/s. Source constants only; no configuration overrides."""
from math import isfinite, floor
from typing import Final
from dataclasses import dataclass

MAX_MM_S: Final = 3000
TRIAL_MM_S: Final = 50
TRIAL_HZ: Final = 2625
MIN_K: Final = 45
MAX_K: Final = 60
PAIRS = ("距离 + 时间", "距离 + 速度", "速度 + 时间")
DISTANCE = {"mm":1, "cm":10, "m":1000}
SPEED = {"mm/s":1, "cm/s":10, "m/s":1000}


def speed_check(value):
    if not isfinite(value) or abs(value)>MAX_MM_S:
        raise ValueError("速度无效或超过固定上限 3 m/s（3000 mm/s），正反向均拒绝")
    return value


def hz_check(hz,k):
    if not isfinite(k) or not MIN_K<=k<=MAX_K:
        raise ValueError("标定系数须在 45–60 pulse/mm 内")
    if not isfinite(hz) or abs(hz)>floor(MAX_MM_S*MIN_K):
        raise ValueError("频率超过固定上限的保守脉冲边界")
    speed_check(hz/k)


@dataclass(frozen=True)
class Motion:
    mm:float
    seconds:float
    speed:float


def solve(pair,distance,seconds,speed,distance_unit='mm',speed_unit='mm/s',reverse=False):
    if pair not in PAIRS or distance_unit not in DISTANCE or speed_unit not in SPEED:
        raise ValueError("无效的输入方式或单位")
    def val(s):
        try:x=float(s)
        except (TypeError,ValueError,OverflowError):raise ValueError("请输入有效数字") from None
        if not isfinite(x) or x<=0:raise ValueError("输入须为正数，方向请单独选择")
        return x
    if pair!=PAIRS[2]:d=val(distance)*DISTANCE[distance_unit]
    if pair!=PAIRS[1]:t=val(seconds)
    if pair!=PAIRS[0]:v=speed_check(val(speed)*SPEED[speed_unit])
    if pair==PAIRS[0]:v=speed_check(d/t)
    elif pair==PAIRS[1]:t=d/v
    else:d=v*t
    if not all(isfinite(x) and x>0 for x in (d,t,v)):
        raise ValueError("换算结果超出数值范围")
    return Motion(-d if reverse else d,t,v)
