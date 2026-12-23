"""Single-segment controller for the original ES3 program. No code download."""
import math
import struct
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from threading import Event
from rail_studio.experiment import bits
from rail_studio.rail import read_words, receive, snapshot
from rail_studio.limits import (NOMINAL, speed_check, hz_check, max_command_hz, segment_speed,
    MAX_SEGMENT_MM, MAX_MM_S, MIN_HZ, PLC_MAX_HZ, TRIAL_HZ, TRIAL_MM_S, TRIAL_DISTANCE_MM)
from rail_studio.plc_link import READ_LIMIT_MS, LinkError, ReadCycle, SlowRead, delay_reason, open_socket, read_limit_ms
from rail_studio.limits import MAX_CURVE_MM_S, PLC_CURVE_HZ, CALIBRATION_ENABLED
from rail_studio import track

PERIOD = .05
STABLE_SAMPLES = 6
ZONE_ADDRS = (502,504,510,512)
ZONE_KEYS = tuple(f"D{i}" for i in ZONE_ADDRS)
ZONE_INPUTS = ('X3','X4','X5','X6')
RING_COUNT_LIMIT = 2**31-1-3*PLC_MAX_HZ
FIELDS = [0,100,200,202,506,1000,1002,1200,2000,2002]


@dataclass(frozen=True)
class Task:
    mm: float
    seconds: float
    k: float = NOMINAL
    lead: float = .05
    stop_by: str = 'segment'
    zones: tuple = ()
    curve_speed: float | None = None
    map_zones: bool = False
    start_inputs: tuple | None = None
    marked_section: str | None = None
    marked_straight: bool = False
    checked_position: int | None = None
    calibration_speed: int | None = None

    def __post_init__(self):
        if not all(map(math.isfinite, (self.mm,self.seconds,self.k,self.lead))):
            raise ValueError("参数必须是有限数")
        if self.stop_by not in ('segment','distance','time'):
            raise ValueError("未知的停车方式")
        if self.calibration_speed is not None:
            if self.map_zones is not True or self.ring or self.two_speed:
                raise ValueError("校准只允许单段四区同速")
            self.check_calibration()
        elif type(self.map_zones) is not bool or (self.map_zones and not self.two_speed):
            raise ValueError("四区映射须指定直线与弯道两档速度")
        if not self.ring and not 0 < abs(self.mm) <= MAX_SEGMENT_MM:
            raise ValueError(f"单段行程须大于 0 且不超过 {MAX_SEGMENT_MM} mm，请核对可用直线距离")
        if not self.ring and not 1 <= self.seconds <= 120:
            raise ValueError("单段时间须在 1–120 s 内。以 3 m/s 运行至少需要 3,000 mm 行程")
        if not 0 <= self.lead <= .3:
            raise ValueError("提前停车时间须在 0–0.3 s 内")
        if self.ring and (not self.mm or self.seconds<=self.lead+.4):
            raise ValueError("环形任务须留出启动确认和提前停车时间，请增加目标或降低速度")
        limit=max_command_hz(self.k)
        if self.speed*self.k > PLC_MAX_HZ and self.k>NOMINAL:
            raise ValueError(f"按当前系数，PLC 频率上限 {PLC_MAX_HZ} Hz 对应 {limit/self.k:.6g} mm/s")
        hz_check(self.hz,self.k)
        if self.hz < MIN_HZ:
            raise ValueError(f"启动频率不能低于 {MIN_HZ} Hz")
        if self.two_speed:
            if not self.ring:
                raise ValueError("双速仅适用于环形任务")
            if (type(self.curve_speed) not in (int,float) or not math.isfinite(self.curve_speed)
                    or not 0 < self.curve_speed <= MAX_CURVE_MM_S):
                raise ValueError(f"弯道速度须大于 0 且不超过 {MAX_CURVE_MM_S} mm/s")
            if self.curve_speed>self.speed or self.curve_hz>self.hz:
                raise ValueError("弯道速度不能高于直线速度")
            if self.curve_speed*self.k>MAX_CURVE_MM_S*NOMINAL or self.curve_hz<MIN_HZ:
                raise ValueError(f"弯道频率须在 {MIN_HZ}–{PLC_CURVE_HZ} Hz 内，请核对速度和系数")
            if self.uses_selector and (self.curve_speed>track.CURVE_MAX_MM_S or self.curve_hz>track.CURVE_MAX_HZ):
                raise ValueError("PLC 起点选档的弯道上限为 100 mm/s 且不超过 5,249 Hz")
        if self.ring:
            if max(self.hz*self.seconds,abs(self.mm)*self.k)>RING_COUNT_LIMIT:
                raise ValueError("预计计数接近 D100 有符号 32 位边界，请缩短任务")
            if self.zones:
                self.check_zones(self.zones)
        elif abs(self.target/self.hz-self.seconds) > .1:
            raise ValueError("频率取整误差过大，请调整参数")
        if self.calibration_speed is not None and self.zones:
            self.check_zones(self.zones)

    @property
    def ring(self):
        return self.stop_by!='segment'

    @property
    def two_speed(self):
        return self.curve_speed is not None

    @property
    def uses_selector(self):
        return self.two_speed and not self.map_zones

    @property
    def start_gear(self):
        # A missing preflight or an occupied gate cannot authorize a straight start.
        return 2 if self.uses_selector and self.marked_straight and self.start_inputs==() else 1

    @property
    def curve_limit_hz(self):
        return min(math.floor(MAX_CURVE_MM_S*self.k),PLC_CURVE_HZ)

    @property
    def curve_hz(self):
        return min(round(self.curve_speed*self.k),self.curve_limit_hz)

    def original_zone_limit(self,key):
        # These are the PLC's stored settings, independent of the scale under test.
        if self.calibration_speed is not None:
            return PLC_CURVE_HZ if key=='D502' else PLC_MAX_HZ
        if not self.two_speed:return TRIAL_HZ
        return self.curve_limit_hz if key=='D502' else max_command_hz(self.k)

    @property
    def running_zones(self):
        if not self.zones or not (self.ring or self.map_zones):
            raise RuntimeError("任务缺少已确认的四区读数")
        if self.calibration_speed is not None:return (self.hz,)*4
        if self.map_zones:return (self.curve_hz,self.hz,self.hz,self.hz)
        if self.uses_selector:return self.zones
        return (self.zones[0],self.hz,*self.zones[2:])

    def check_zones(self,values,*,applied=False):
        minimum=0 if self.uses_selector else MIN_HZ
        if len(values)!=4 or any(type(x) is not int or x<minimum for x in values):
            raise ValueError("四区均须有有效速度，请核对设备速度设置")
        expected=self.running_zones if applied else self.zones
        if expected and tuple(values)!=expected:
            diff="、".join(f"{key} 期望 {want} 实读 {got} Hz"
                          for key,want,got in zip(ZONE_KEYS,expected,values) if want!=got)
            raise RuntimeError("分区速度发生变化，请停机核对 · "+diff)
        if self.uses_selector:
            # RailStart drives D506 directly. Stored OEM speeds are not setpoints.
            for value in values:hz_check(value,NOMINAL)
            return
        if self.two_speed or self.map_zones:
            if not (self.map_zones and applied):
                for key,value in zip(ZONE_KEYS,values):
                    limit=self.original_zone_limit(key)
                    if value>limit:
                        raise ValueError(f"原 {key}={value} 超出分区上限 {limit} Hz")
            return
        if not applied and values[1]!=self.hz and values[1]>TRIAL_HZ:
            raise ValueError("原 D504 超出可恢复的分区范围，请先核对设备速度")
        if any(x>min(self.hz,TRIAL_HZ) for x in (values[0],values[2],values[3])):
            raise ValueError("弯道或 A/B 分区高于指定直线速度或原分区上限，请先核对四区")

    @property
    def speed(self):
        return segment_speed(self.mm,self.seconds)

    @property
    def project_run(self):
        return self.ring or self.speed>TRIAL_MM_S or self.hz>TRIAL_HZ or abs(self.mm)>TRIAL_DISTANCE_MM

    @property
    def hz(self):
        cap=TRIAL_MM_S if self.speed<=TRIAL_MM_S else MAX_MM_S
        return min(round(self.speed*self.k),math.floor(cap*self.k))

    def check_calibration(self):
        if self.calibration_speed is not None:
            if self.calibration_speed not in CALIBRATION_ENABLED:
                raise ValueError("该校准速度尚未开放")
            if not 0 < abs(self.mm) <= TRIAL_DISTANCE_MM:
                raise ValueError(f"校准单段须大于 0 且不超过 {TRIAL_DISTANCE_MM} mm")
            if self.seconds != max(1., abs(self.mm)/self.calibration_speed):
                raise ValueError("校准行程与选定速度不匹配")
            return
        if self.project_run:
            raise ValueError(f"距离校准限定 {TRIAL_DISTANCE_MM} mm、{TRIAL_MM_S} mm/s、{TRIAL_HZ} Hz 以内。项目速度请使用「运动控制」。")

    def zone_notice(self,values):
        if not self.uses_selector:return ""
        unusual=[f"{key}={hz} Hz" for key,hz in zip(ZONE_KEYS,values)
                 if not MIN_HZ<=hz<=self.original_zone_limit(key)]
        return ("原厂分区超出常用范围（"+"、".join(unusual)+"）。本次选档不使用这些值，切回原厂操作前请核对。\n"
                if unusual else "")

    def input_notice(self):
        if not self.start_inputs:return ""
        notice=f"预检时 {'、'.join(self.start_inputs)} 已触发。请现场核对平台位置、传感器和驶离方向。"
        if not self.ring:notice+="单段仅可向直线段驶离。"
        return notice+"\n"

    def confirmation(self):
        if self.calibration_speed is not None:
            return (f"四区原值 {' / '.join(map(str,self.zones))} Hz，临时统一为 {self.hz} Hz。\n"
                    "停稳后核对并恢复四区和方向。通信或写入异常时可能保留临时设置。\n")
        if self.map_zones:
            names=('弯道','出弯','S3 / A','S2 / B')
            rows=[f"{key}  {name}    {old:,} → {new:,} Hz" if old!=new else
                  f"{key}  {name}    保持 {old:,} Hz"
                  for key,name,old,new in zip(ZONE_KEYS,names,self.zones,self.running_zones)]
            return (f"直线 {self.speed:g} mm/s，弯道 {self.curve_speed:g} mm/s。\n"
                    + "\n".join(rows) + "\n"
                    "出弯或经过 S2/S3 时可能加速。D502 也影响点动。\n"
                    "请确认两台均有足够的入弯减速余量、设备侧限速和断线停车有效。\n"
                    "停稳后核对并恢复。若断线或恢复失败，临时参数可能保留。\n")
        if self.two_speed:
            entry,exit=track.gates(self.sign)
            return (self.zone_notice(self.zones)+
                    f"直线 {self.speed:g} mm/s（{self.hz} Hz），弯道 {self.curve_speed:g} mm/s（{self.curve_hz} Hz）。\n"
                    f"X{entry} 入弯，X{exit} 出弯。S2/S3 可切直线档。\n"
                    "请确认全环通行、设备侧独立限速、失联停车及最不利负载下的入弯减速距离已验证。\n")
        if self.ring:
            values='  '.join(f'{name} {hz/self.k:.2f}' for name,hz in zip(('弯道','弯后','A','B'),self.running_zones))
            change=(f"临时写入 D504/D505：{self.zones[1]} → {self.hz} Hz，停稳后核对并恢复。"
                    if self.zones[1]!=self.hz else f"D504 已为 {self.hz} Hz，无需写入。")
            return (f"{change}\n本次分区速度（mm/s）  {values}\n"
                    "请确认全环通行、分区速度和制停余量已核实，设备侧独立限速与断线停车有效。\n")
        if not self.project_run:
            return ""
        return (f"本段超过低速调试范围。按指令速度，每 {PERIOD*1000:g} ms 约行进 {self.speed*PERIOD:.1f} mm。\n"
                "请确认当前方向有足够直线行程与制停余量，不跨变速点，设备侧独立限速和断线停车有效。\n")

    @property
    def target(self):
        return abs(round(self.mm*self.k))

    @property
    def sign(self):
        return -1 if self.mm < 0 else 1


class PLC:
    def __init__(self,sock):
        self.s=sock
        self.clock,self.sleep=time.monotonic,time.sleep
        self.zero=self.clock()
        self.tid=100
        self.selector=None

    def sample(self, *, read_track=False):
        start=self.clock()
        cycle=ReadCycle(self.clock)
        stamp,t,d=snapshot(self.s,1,cycle)
        ts=t-self.zero
        x=cycle.read("X0–X6",bits,self.s,2,0x6000,7,8)
        tx=self.clock()-self.zero
        xstamp=datetime.now().astimezone().isoformat(timespec="milliseconds")
        m=cycle.read("M10–M51",bits,self.s,1,10,42,9)
        mode=cycle.read("M500–M501",bits,self.s,1,500,2,10)
        busy=cycle.read("SM460",bits,self.s,1,0x4000+460,1,11)[0]
        block=cycle.read("D502–D513",read_words,self.s,12,1,502,12)
        # The same block contains another signed D506 read. Keep it for the
        # report only. All motion checks still use the original snapshot.
        lo,hi=struct.unpack_from(">Hh",block,2*(506-502))
        late_hz=hi*65536+lo
        zones={}
        for addr in ZONE_ADDRS:
            low,high=struct.unpack_from(">HH",block,2*(addr-502))
            zones[f'D{addr}']=low+65536*high
        if not all(math.isfinite(v) for v in d.values()):
            raise ValueError("寄存器数值异常")
        profile=cycle.read("起点选档状态",track.read_status,self.s) if self.selector or read_track else {}
        return dict(pc_time=stamp,t_s=ts,x_time_s=tx,x_pc_time=xstamp,read_ms=(self.clock()-start)*1000,
                    d506_time_s=cycle.received['D506']-self.zero,D506_late=late_hz,
                    d506_late_time_s=cycle.received['D502–D513']-self.zero,
                    position_request_s=start-self.zero,
                    slow_read=cycle.slowest,slow_ms=cycle.ms,
                    **{f'D{i}':d[i] for i in FIELDS},
                    **{f'X{i}':v for i,v in enumerate(x)},
                    **{f'M{i}':m[i-10] for i in (10,11,12,13,20,21,50,51)},
                    M500=mode[0],M501=mode[1],SM460=busy,**zones,**profile)

    def write(self,key,value,*,start_task=None,cancel=None,restoring=False):
        if (key=='M11' and value==1) or key=='D1528':
            if type(start_task) is not Task:
                raise ValueError("禁止无任务启动")
            start_task.__post_init__()
            now=self.sample()
            verify(now,start_task)
            if now['M500']!=int(start_task.sign<0):
                raise RuntimeError("启动前频率或方向不匹配")
            if cancel is None or cancel.is_set():
                raise RuntimeError("已取消启动")
            if self.selector or start_task.uses_selector or key=='D1528':
                if (not self.selector or self.selector.task!=start_task or key!='D1528'
                        or value!=self.selector.token):
                    raise RuntimeError("起点选档启动方式或任务不符")
                return self.selector.commit(now,cancel)
        if key in ('M11','M12','M500') and value in (0,1):
            pdu=struct.pack('>BHH',5,int(key[1:]),65280 if value else 0)
            expected=pdu
        elif key in ZONE_KEYS and type(start_task) is Task and start_task.map_zones:
            start_task.__post_init__()
            index=ZONE_KEYS.index(key)
            target=start_task.running_zones[index]
            original=start_task.zones[index]
            if type(value) is not int or original==target or value!=(original if restoring else target):
                raise ValueError(f"{key} 与本次四区映射或原始备份不匹配")
            if not restoring and (cancel is None or cancel.is_set()):
                raise RuntimeError("已取消四区映射")
            pdu=struct.pack('>BHHBHH',16,ZONE_ADDRS[index],2,4,value & 0xffff,value >> 16)
            expected=pdu[:5]
        elif key=='D504' and type(value) is int and MIN_HZ<=value<=PLC_MAX_HZ:
            if type(start_task) is not Task or not start_task.ring or start_task.two_speed or not start_task.zones:
                raise ValueError("禁止无环形任务写入 D504")
            start_task.__post_init__()
            original=start_task.zones[1]
            if original==start_task.hz or value!=(original if restoring else start_task.hz):
                raise ValueError("D504 写入值与已核对的任务不符")
            if not restoring and (cancel is None or cancel.is_set()):
                raise RuntimeError("已取消弯后速度设置")
            pdu=struct.pack('>BHHBHH',16,504,2,4,value & 0xffff,value >> 16)
            expected=pdu[:5]
        elif key=='D502' and type(value) is int and MIN_HZ<=value<=PLC_MAX_HZ:
            # Only a validated single-segment task can temporarily exceed the zone limit.
            if value>TRIAL_HZ:
                if type(start_task) is not Task or start_task.ring or value!=start_task.hz:
                    raise ValueError("超出分区频率的写入须匹配本次运动任务")
                start_task.__post_init__()
                if cancel is None or cancel.is_set():
                    raise RuntimeError("已取消速度设置")
            pdu=struct.pack('>BHHBHH',16,502,2,4,value & 0xffff,value >> 16)
            expected=pdu[:5]
        else:
            raise ValueError("不允许的写操作")
        return self._exchange_write(pdu,expected)

    def _exchange_write(self,pdu,expected):
        self.tid+=1
        sent=self.clock()
        try:
            self.s.sendall(struct.pack('>HHHB',self.tid,0,len(pdu)+1,1)+pdu)
            header=receive(self.s,7)
            if header!=struct.pack('>HHHB',self.tid,0,len(expected)+1,1) or receive(self.s,len(expected))!=expected:
                raise ConnectionError("写应答不匹配")
        except TimeoutError as exc:
            raise LinkError("写入超时","命令状态未知，请立即核对现场。") from exc
        except OSError as exc:
            raise LinkError("写入未确认",f"{exc}，命令状态未知，请立即核对现场。") from exc
        return sent


def connect():
    return PLC(open_socket())


def interlocks(r):
    return [k for k in ('X1','X2','M10','M13','M50','M51','M501','D200') if r[k]]


def zone_inputs(r, previous=None):
    """Active zone inputs, or only rising edges when a previous sample is given."""
    return tuple(k for k in ZONE_INPUTS if r[k] and (previous is None or not previous[k]))


IDLE_KEYS = ('M11','M12','M21','D202','SM460','D1200','D1000')


def idle(r):
    return not any(r[k] for k in IDLE_KEYS)


def stable_count(row, previous_position, count):
    # A non-idle sample must never be the first of six, even when D100 is unchanged.
    if not idle(row):
        return 0
    return count+1 if row['D100']==previous_position else 1


def speed_guard(r,task=None):
    for key in ('D502','D504','D510','D512','D506'):
        # D506 can retain the previous run's signed command while idle.
        hz_check(r[key],NOMINAL)
        if task and task.map_zones and task.zones and key in ZONE_KEYS:
            # During preparation / restoration each word pair can only be
            # the verified original or the per-register target, never a mix.
            i=ZONE_KEYS.index(key)
            if r[key] not in (task.zones[i],task.running_zones[i]):
                raise RuntimeError(f"{key} 发生未经确认的分区变化")
            if r[key]==task.running_zones[i]:hz_check(r[key],task.k)
            continue
        if task and key==('D504' if task.ring else 'D502') and r[key]==task.hz:
            hz_check(r[key],task.k)
            continue
        if key!='D506':
            limit=task.original_zone_limit(key) if task else TRIAL_HZ
            if task and task.uses_selector:limit=PLC_MAX_HZ
            if not 0<=r[key]<=limit:
                raise RuntimeError(f"{key}={r[key]} 超出分区频率范围 0–{limit} Hz")
        if key=='D506' and r['M21']:
            if task:hz_check(r[key],task.k)
            if abs(r[key])>(task.hz if task else TRIAL_HZ):
                raise RuntimeError("运行指令超过本次任务频率")
    check_feedback(r)


def check_feedback(r):
    for key in ('D1200','D2000','D2002'):
        speed_check(r[key])
    for key in ('D1000','D1002'):
        speed_check(r[key]*2.4765)


def check_stationary(r, start_inputs=None):
    blocked=interlocks(r)
    reasons=[]
    names={'X1':'伺服报警','X2':'急停','D200':'复位'}
    if blocked:
        reasons.append("联锁信号 " + "、".join(f"{k} {names.get(k,'')}".strip() for k in blocked))
    if not idle(r):
        reasons.append("尚未空闲 " + "、".join(f"{k}={r[k]:g}" for k in IDLE_KEYS if r[k]))
    if start_inputs is not None and zone_inputs(r)!=start_inputs:
        reasons.append("变速输入与预检不符，请重新检查")
    if r['read_ms']>read_limit_ms(r):
        if not reasons:
            raise SlowRead("禁止启动 · "+delay_reason(r))
        reasons.append(delay_reason(r))
    if reasons:
        raise RuntimeError("禁止启动 · "+"。".join(reasons))


RESET_FAULTS=(3,8)


def check_reset_snapshot(row, expected, *, released=False):
    check_stationary(row)
    if row['D0']!=3 or row['D1002'] or row['D2000']:
        raise RuntimeError("未确认静止，请核实设备状态")
    if any(row[k]!=expected[k] for k in ('D100','M500',*ZONE_KEYS,*ZONE_INPUTS)):
        raise RuntimeError("位置、方向、输入或四区发生变化，请重新检查")
    if released:
        track.require_ready(row)
    elif (row['track_state']!=track.FAULT or row['track_fault'] not in RESET_FAULTS or
          any(row[k]!=expected[k] for k in ('track_state','track_fault','track_token','track_request'))):
        raise RuntimeError("故障或任务与确认时不符，请重新检查")


def reset_selector_fault(plc, expected, stop):
    """One operator-confirmed maintenance pulse. Never write task or motion words."""
    def inspect(released=False):
        row=plc.sample(read_track=True)
        check_reset_snapshot(row,expected,released=released)
        # M1508 idle, M1509 blocked, M1510 pending, M1515 service reset.
        flags=bits(plc.s,1,1508,8,14)
        if flags[:3]!=[1,0,0] or flags[7]:
            raise RuntimeError("PLC 未允许复位或维护位未释放，请现场核对")
        return row['track_scan']

    previous=inspect()
    if stop.wait(.1):raise RuntimeError("已取消复位")
    if inspect()==previous:
        raise RuntimeError("PLC 扫描计数未更新，请检查 RUN 状态")
    if stop.is_set():raise RuntimeError("已取消复位")

    def pulse(active):
        data=struct.pack('>BHH',5,1515,0xff00 if active else 0)
        plc._exchange_write(data,data)

    try:
        try:
            pulse(True)
            plc.sleep(.09)
            flags=bits(plc.s,1,1510,6,15)
        finally:
            pulse(False)
        plc.sleep(.1)
        first=inspect(released=True)
        plc.sleep(.08)
        if inspect(released=True)==first or not (flags[0] and flags[5]):
            raise RuntimeError("未确认维护复位握手或 PLC 扫描更新")
    except Exception as exc:
        raise RuntimeError(f"复位结果未确认，请保持动力隔离，核对 M1515 和设备状态。{exc}") from exc


def verify(r,task=None,*,applied=True):
    # Ordinary single segments cannot replace all four zones before starting.
    speed_guard(r,task if applied or (task and (task.ring or task.map_zones)) else None)
    check_stationary(r,task.start_inputs if task else None)
    if task and (task.ring or task.map_zones):
        task.check_zones(tuple(r[k] for k in ZONE_KEYS),applied=applied)
        if (task.two_speed or task.map_zones) and (r['D0']!=3 or r['D1002'] or r['D2000']):
            raise RuntimeError("未确认设备处于静止状态")
        if task.calibration_speed is not None and task.checked_position is not None and r['D100']!=task.checked_position:
            raise RuntimeError("校准起点位置已变化，请重新测量并预检")
        if task.uses_selector:
            if len(zone_inputs(r))>1:
                raise RuntimeError("多个变速输入同时触发，请核对现场")
            if task.checked_position is not None and r['D100']!=task.checked_position:
                raise RuntimeError("起点位置已变化，请重新标记并预检")
            if not applied:track.require_ready(r)
            track.check_limits(r,task)
        return
    if task and applied:
        if r['D502']!=task.hz:
            raise RuntimeError("启动前频率与本次任务不匹配")
    elif not MIN_HZ<=r['D502']<=TRIAL_HZ:
        raise RuntimeError("原 D502 不在可恢复的调试范围，拒绝改写")


class Session:
    def __init__(self,plc,task,stop=None,notify=None,save_original=None):
        self.p=plc
        self.task=task
        self.selector=track.Selector(plc,task) if task.uses_selector else None
        self.p.selector=self.selector
        self.stop=stop or Event()
        self.notify=notify or (lambda r:None)
        # Ring runs stream their full sample log separately.
        self.rows=deque(maxlen=128) if task.ring else []
        self.start_rows=[]  # Ring runs discard early samples from self.rows.
        self.first_active=self.last_position=self.last_change=None
        self.motion_start=None
        self.peak_speed=0.
        self.command_peak_hz=0
        self.exit_input='X6' if task.sign>0 else 'X5'
        self.exit_seen=False
        self.setpoint_seen=False
        self.stop_interlock=False
        self.log=[]
        self.result={}
        self.pending=False
        self.changed={}
        self.d504_restored=False
        self.mapping_verified=False
        self.mapping_restored=False
        self.mapping_uncertain=False
        self.old={}
        self.stopped=False
        self.save_original=save_original

    def get(self,phase):
        row=self.p.sample()
        row['phase']=phase
        if phase=='运动' and row['M21'] and row['D202']==10:
            if abs(row['D506'])>abs(self.command_peak_hz):
                self.command_peak_hz=row['D506']
            self.exit_seen |= bool(row[self.exit_input]) or bool(self.selector and row['track_sensor']==self.selector.exit)
            self.setpoint_seen |= (row['D506']==self.task.sign*self.task.hz and
                                   (not self.selector or row['track_state']==track.STRAIGHT))
        row['motion_s']=None if self.motion_start is None else self.p.clock()-self.motion_start
        if phase in ('运动','停车确认'):
            self.peak_speed=max(self.peak_speed,abs(row['D1200']))
            if self.first_active is None and row['D202']==10:
                self.first_active=row['t_s']
            if self.first_active is not None and row['D100']!=self.last_position:
                self.last_position=row['D100']
                self.last_change=row['t_s']
            if phase=='停车确认' and interlocks(row):
                self.stop_interlock=True
        self.rows.append(row)
        if phase=='启动前' or (phase=='运动' and len(self.start_rows)<6):
            self.start_rows.append(row)
        self.notify(row.copy())
        return row

    def put(self,k,v,*,restoring=False):
        self.log.append([self.p.clock()-self.p.zero,k,v,'未确认'])
        setting = ((k=='M11' and v) or k=='D1528' or (k=='D502' and v==self.task.hz) or k=='D504'
                   or (self.task.map_zones and k in ZONE_KEYS))
        sent=self.p.write(k,v,start_task=self.task if setting else None,cancel=self.stop,restoring=restoring)
        self.log[-1][0]=sent-self.p.zero
        self.log[-1][-1]='已应答'
        return sent

    def preflight(self,*,manual=False):
        first=None
        rounds=2 if manual else 4
        for i in range(rounds):
            r=self.get('预检')
            verify(r,self.task,applied=False)
            if first and any(r[k]!=first[k] for k in ('D100','M500',*ZONE_KEYS)):
                raise RuntimeError("预检期间位置或参数变化")
            if first and zone_inputs(r)!=zone_inputs(first):
                raise RuntimeError("预检期间变速输入发生变化")
            if first and self.task.uses_selector:
                if first['track_scan']==r['track_scan']:
                    raise RuntimeError("双速 PLC 扫描计数未更新")
                if any(first[k]!=r[k] for k in ('straight_limit','curve_limit','straight_guard')):
                    raise RuntimeError("双速 PLC 许可参数发生变化")
            first=r
            if i+1<rounds:self.p.sleep(.08)
        return r

    def request_stop(self):
        # M12 first, no replay of start even on an ambiguous response.
        first_error=None
        writes=[('M12',1)]
        if not self.selector:writes.append(('M11',0))
        for k,v in writes:
            try:self.put(k,v)
            except Exception as exc:
                if first_error is None:first_error=exc
        self.p.sleep(.08)
        self.put('M12',0)
        if first_error is not None:raise first_error

    def finish(self):
        self.request_stop()
        deadline=self.p.clock()+3
        last=None
        stable=0
        while self.p.clock()<deadline:
            r=self.get('停车确认')
            stable=stable_count(r,last,stable)
            if stable>=STABLE_SAMPLES:
                self.stopped=True
                self.pending=False
                return r
            last=r['D100']
            self.p.sleep(PERIOD)
        raise RuntimeError("未确认停止，请立即现场确认")

    def _mapping_snapshot(self,phase,expected,position=None,*,restoring):
        r=self.get(phase)
        if not restoring:
            check_stationary(r,self.task.start_inputs)
        if (not idle(r) or interlocks(r) or r['D0']!=3 or r['D1002'] or r['D2000']
                or r['read_ms']>READ_LIMIT_MS):
            raise RuntimeError(f"{phase}未确认静止、联锁或通信状态异常")
        if position is not None and r['D100']!=position:
            raise RuntimeError(f"{phase}位置发生变化")
        for key,value in expected.items():
            if r[key]!=value:
                raise RuntimeError(f"{phase} {key} 回读不符，期望 {value}，实读 {r[key]}")
        speed_guard(r,self.task)
        return r

    def _map_parameters(self,position=None,*,restoring=False):
        """Keep the entire four-zone image and direction consistent at every step."""
        a=self.task
        target={'M500':int(a.sign<0),**dict(zip(ZONE_KEYS,a.running_zones))}
        expected={**self.old,**self.changed}
        if restoring:
            if self.stop_interlock:
                raise RuntimeError("四区写入、回读或联锁异常，未自动恢复，请核对写前备份")
            target={k:self.old[k] for k in reversed(self.changed)}
        phase='四区恢复' if restoring else '四区设置'
        for key,value in target.items():
            if expected[key]==value:continue
            r=self._mapping_snapshot(phase+'前',expected,position,restoring=restoring)
            position=r['D100']
            if not restoring and self.stop.is_set():
                raise RuntimeError("已取消四区设置")
            self.mapping_uncertain=True
            self.put(key,value,restoring=restoring)
            expected[key]=value
            if not restoring:self.changed[key]=value
            self._mapping_snapshot(phase+'后',expected,position,restoring=restoring)
            self.mapping_uncertain=False
        if restoring:
            self.mapping_restored=True
            self.d504_restored='D504' in self.changed
        else:
            self.mapping_verified=True

    def restore(self):
        if self.task.map_zones:
            # Leave an ambiguous write untouched; keep the original exception
            # (including the TCP failure kind) for the operator and trial log.
            if self.changed and not self.mapping_uncertain:
                self._map_parameters(self.rows[-1]['D100'],restoring=True)
            return
        release=self.selector and self.selector.armed
        if self.selector and not release and any(k=='双速请求' for _,k,_,_ in self.log):
            raise RuntimeError("双速请求写入未确认，不再写入，请现场核对任务及方向")
        if not self.changed and not release:return
        if self.task.ring and any(k=='D504' and ack!='已应答' for _,k,_,ack in self.log):
            raise RuntimeError("D504 写入未确认，不再发写指令，请现场核对 D504/M500")
        r=self.get('恢复前')
        if not idle(r) or interlocks(r) or any(r[k]!=v for k,v in self.changed.items()):
            raise RuntimeError("现场状态或参数改变，未恢复，核对 "+("D504/M500" if self.task.ring else "D502/M500"))
        if self.task.ring:
            self.task.check_zones(tuple(r[k] for k in ZONE_KEYS),applied='D504' in self.changed)
            if r['read_ms']>READ_LIMIT_MS:raise SlowRead(delay_reason(r)+"，未恢复")
        if release:
            self.selector.release(r)
            cleared=self.get("双速释放确认")
            track.require_ready(cleared)
            # A stopped carrier can rest on a sensor. Releasing the request
            # is not another start; validate idle, interlocks and original data.
            if (not idle(cleared) or interlocks(cleared) or cleared['read_ms']>READ_LIMIT_MS
                    or cleared['D100']!=r['D100']):
                raise RuntimeError("双速释放后未确认静止，请核对方向及现场状态")
            speed_guard(cleared,self.task)
            self.task.check_zones(tuple(cleared[k] for k in ZONE_KEYS))
            if cleared['M500']!=int(self.task.sign<0):raise RuntimeError("释放后方向变化")
        for k in reversed(self.changed):
            self.put(k,self.old[k],restoring=True)
        r=self.get('恢复后')
        if self.task.ring:self.task.check_zones(tuple(r[k] for k in ZONE_KEYS))
        if any(r[k]!=self.old[k] for k in self.changed):
            raise RuntimeError("参数恢复校验失败")
        self.d504_restored="D504" in self.changed

    def run(self, *, before_start=None):
        p,a=self.p,self.task
        a.__post_init__()
        if (a.ring or a.map_zones) and not a.zones:raise RuntimeError("任务缺少已确认的四区读数")
        if a.calibration_speed is not None and (a.start_inputs is None or a.checked_position is None):
            raise RuntimeError("缺少校准起点预检读数")
        if self.selector and (a.start_inputs is None or a.checked_position is None):
            raise RuntimeError("起点选档缺少已确认的起点读数")
        r=self.preflight()
        if a.start_inputs is None and zone_inputs(r):
            raise RuntimeError("起点变速输入未经确认，请重新预检")
        self.old={k:r[k] for k in ((*ZONE_KEYS,'M500') if a.ring or a.map_zones else ('D502','M500'))}
        if a.map_zones and not self.save_original:
            raise RuntimeError("缺少四区写前备份，禁止启动")
        if self.save_original:self.save_original(self.old)
        desired={'D502':a.hz,'M500':int(a.sign<0)}
        # Minimise the time the shared start-speed register contains a high
        # value. restore() unwinds changed fields in reverse order.
        if a.map_zones:
            desired={}
        elif a.uses_selector:
            desired={'M500':int(a.sign<0)}
        elif a.ring:
            desired={'M500':int(a.sign<0),'D504':a.hz}
        elif a.hz>TRIAL_HZ:
            desired={'M500':int(a.sign<0),'D502':a.hz}
        if self.stop.is_set():raise RuntimeError("已取消")
        try:
            if a.map_zones:
                self._map_parameters(r['D100'])
            for key,v in desired.items():
                if v!=r[key]:
                    if key=='D504':
                        current=self.get('弯后设置前')
                        verify(current,a,applied=False)
                        if current['D100']!=r['D100'] or current['M500']!=desired['M500']:
                            raise RuntimeError("弯后设置前位置或方向变化")
                    if self.stop.is_set():raise RuntimeError("已取消")
                    self.changed[key]=v
                    self.put(key,v)
            if self.selector:
                current=self.get('双速准备前')
                verify(current,a,applied=False)
                if current['D100']!=r['D100']:raise RuntimeError("双速准备前位置变化")
                self.log.append([p.clock()-p.zero,'双速请求',self.selector.token,'未确认'])
                self.selector.arm(current,self.stop)
            preflight_pos=r['D100']
            r=self.get('启动前')
            verify(r,a)
            if a.map_zones and (r['D100']!=preflight_pos or r['M500']!=int(a.sign<0)):
                raise RuntimeError("四区设置后位置或方向发生变化")
            if self.selector:
                self.selector.check(r,(track.ARMED,))
                if current['D100']!=r['D100']:raise RuntimeError("双速回读期间位置变化")
                self.log[-1][-1]='已应答'
            initial_pos=r['D100']
            if self.stop.is_set() or any(r[k]!=v for k,v in desired.items()):
                raise RuntimeError("取消或参数回读不符")
            if before_start is not None:
                before_start()
            self.pending=True
            start=self.put('D1528',self.selector.token) if self.selector else self.put('M11',1)
            self.motion_start=start
            deadline=start+a.seconds-a.lead if a.stop_by!='distance' else math.inf
            expected_curve=False
            straight_origin=None
            curve_input='X5' if a.sign>0 else 'X6'
            released=seen=False
            previous=0
            last_progress=start
            due=start
            while True:
                if self.stop.is_set():raise RuntimeError("手动停止")
                if seen and a.project_run and p.clock()>=deadline:
                    break
                r=self.get('运动')
                speed_guard(r,a)
                now=p.clock()
                elapsed=now-start
                blocked=interlocks(r)
                if r['M12']:blocked.append('M12')
                if not a.ring:
                    # The first comparison uses the verified pre-start sample.
                    blocked.extend(zone_inputs(r,self.rows[-2]))
                if blocked:
                    raise RuntimeError("联锁、现场停止或变速区触发 · "+"、".join(blocked))
                if a.ring or a.map_zones:
                    a.check_zones(tuple(r[k] for k in ZONE_KEYS),applied=True)
                if r['M500']!=int(a.sign<0) or any(r[k]!=v for k,v in desired.items()):
                    raise RuntimeError("运动中频率或方向设置发生变化")
                if r['read_ms']>READ_LIMIT_MS:
                    raise RuntimeError(delay_reason(r))
                if now-due>READ_LIMIT_MS/1000:
                    raise RuntimeError(f"采样延迟 {(now-due)*1000:.1f} ms，超过 {READ_LIMIT_MS} ms")
                active=r['M21'] and r['D202']==10
                if self.selector and (r['track_fault'] or r['track_state']==track.FAULT):
                    raise RuntimeError(track.fault_message(r))
                if not self.selector and not released and elapsed>=.08:
                    self.put('M11',0)
                    released=True
                if active:
                    if seen:
                        prior=self.rows[-2]
                        dt=r['t_s']-prior['t_s']
                        if dt<=0:raise RuntimeError("采样时间异常")
                        # D100 is sampled between the request and its reply.
                        # Bound both this interval and total travel since start.
                        pulses=abs(r['D100']-prior['D100'])
                        window=r['t_s']-prior['position_request_s'] if a.project_run else dt
                        cap=max_command_hz(a.k)
                        if pulses>math.ceil(cap*window):
                            raise RuntimeError("位置脉冲差分超过 3 m/s 对应的频率上限")
                        if a.project_run and abs(r['D100'])>math.ceil(cap*(r['t_s']+p.zero-start)):
                            raise RuntimeError("累计脉冲超过 3 m/s 对应的行程上限")
                    # D100 is sampled before the mode bits and may still be from the previous run.
                    if not seen and elapsed<.08 and initial_pos and r['D100']==initial_pos:
                        due+=PERIOD
                        p.sleep(max(0,due-p.clock()))
                        continue
                    if self.selector:
                        self.selector.observe(r)
                        if expected_curve and r['D506']*a.sign!=a.curve_hz:
                            raise RuntimeError(f"{curve_input} 触发后仍未切回弯道频率")
                        expected_curve=bool(r[curve_input] and r['D506']*a.sign!=a.curve_hz)
                    elif a.ring:
                        if r['D506']*a.sign not in a.running_zones:
                            raise RuntimeError(f"环形方向或指令频率异常 · D506={r['D506']} Hz")
                        # X is read after D506. Allow the next snapshot to
                        # confirm a curve edge, never force a faster command.
                        if expected_curve and r['D506']*a.sign!=a.running_zones[0]:
                            raise RuntimeError(f"{curve_input} 已触发，未确认切换至弯道频率")
                        expected_curve=bool(r[curve_input] and r['D506']*a.sign!=a.running_zones[0])
                        if a.map_zones and a.hz>a.curve_hz:
                            if abs(r['D506'])==a.curve_hz:
                                straight_origin=None
                            elif straight_origin is None:
                                straight_origin=previous
                            elif r['D100']*a.sign-straight_origin>MAX_SEGMENT_MM*a.k:
                                raise RuntimeError("直线指令持续超过单段行程上限，未确认入弯减速")
                    elif r['D506']!=a.hz*a.sign:
                        zones=[k for k in ('D502','D504','D510','D512') if r[k]==abs(r['D506'])]
                        note="，与分区 "+"、".join(zones)+" 一致" if zones else ""
                        raise RuntimeError(f"指令速度或方向不符 · D506 期望 {a.hz*a.sign} Hz，实读 {r['D506']} Hz{note}")
                    pos=r['D100']*a.sign
                    if pos<previous or pos>a.hz*(elapsed+.12)+5:
                        raise RuntimeError("位置反向、突跳或清零")
                    if pos>RING_COUNT_LIMIT:
                        raise RuntimeError("脉冲接近计数边界，请确认停车")
                    if pos>previous:last_progress=now
                    previous=pos
                    seen=True
                    if now-last_progress>.4:raise RuntimeError("位置未更新")
                    lead_hz=abs(r['D506']) if a.ring else a.hz
                    if (a.stop_by!='time' and pos>=a.target-lead_hz*a.lead) or now>=deadline:
                        break
                elif seen or elapsed>.4:
                    raise RuntimeError("启动未确认或提前退出")
                if self.selector and not self.stop.is_set():
                    self.selector.heartbeat()
                due+=PERIOD
                if seen and a.project_run:
                    # Do not wait for another full Modbus cycle at the stop deadline.
                    # Move the penultimate poll earlier if it would straddle the deadline.
                    if due>=deadline-1e-9:
                        due=deadline
                    elif deadline-due<PERIOD/2:
                        due=deadline-PERIOD/2
                p.sleep(max(0,due-p.clock()))
            sent=p.clock()-start
            end=self.finish()
            if self.stop_interlock:
                raise RuntimeError("停车期间联锁触发，位置无效")
            if self.selector:self.selector.check(end,(track.FINISHED,))
            window=self.last_change-self.first_active
            mm=end['D100']/a.k
            self.result=dict(position_mm=mm,error_mm=None if a.stop_by=='time' else mm-a.mm,stop_request_s=sent,
                             command_mm_s=self.command_peak_hz/a.k,
                             peak_d1200_mm_s=self.peak_speed,pulse_window_s=window,
                             time_error_s=None if a.stop_by=='distance' else window-a.seconds)
            if a.ring:
                self.result.update(straight_setpoint_mm_s=a.sign*a.hz/a.k,
                                   exit_input=self.exit_input,exit_seen=self.exit_seen,
                                   setpoint_seen=self.setpoint_seen)
            if a.map_zones and a.ring:
                self.result.update(curve_setpoint_mm_s=a.curve_hz/a.k)
            if self.selector:
                self.result.update(curve_setpoint_mm_s=a.curve_hz/a.k,track_events=end['track_events'])
        finally:
            if self.pending:
                try:self.finish()
                except Exception as exc:
                    raise RuntimeError("停车未确认，请立即现场处置！断线可能持续运行，检查 M11/M12、D502、D504、M500") from exc
            self.restore()
        return self.result
