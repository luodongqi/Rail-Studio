"""Single-segment controller for the original ES3 program. No code download."""
import math
import socket
import struct
import time
from dataclasses import dataclass
from datetime import datetime
from threading import Event
from rail_studio.experiment import NOMINAL, bits
from rail_studio.rail import read_words, receive, snapshot
from rail_studio.limits import speed_check,hz_check,TRIAL_HZ,TRIAL_MM_S,MIN_K

IP = '192.168.1.5'
PERIOD = .05
FIELDS = [0,100,200,202,506,1000,1002,1200,2000,2002]


@dataclass(frozen=True)
class Task:
    mm: float
    seconds: float
    k: float = NOMINAL
    lead: float = .05

    def __post_init__(self):
        if not all(map(math.isfinite, (self.mm,self.seconds,self.k,self.lead))):
            raise ValueError("参数必须是有限数")
        if not (0 < abs(self.mm) <= 1000 and 1 <= self.seconds <= 120
                and 45 <= self.k <= 60 and 0 <= self.lead <= .3):
            raise ValueError("调试范围：非零且不超过 1000 mm，1–120 s，45–60 pulse/mm，提前量 0–0.3 s")
        speed_check(self.mm/self.seconds)
        hz_check(self.hz,self.k)
        if abs(self.mm)/self.seconds > TRIAL_MM_S or not 201 <= self.hz <= TRIAL_HZ:
            raise ValueError("超出首轮调试范围：≤50 mm/s 且 201–2625 pulse/s")
        if abs(self.target/self.hz-self.seconds) > .1:
            raise ValueError("频率取整误差过大，请调整参数")

    @property
    def hz(self):
        # Do not let rounding put a requested 50 mm/s above the trial cap.
        return min(round(abs(self.mm)*self.k/self.seconds),math.floor(TRIAL_MM_S*self.k))

    @property
    def target(self):
        return abs(round(self.mm*self.k))

    @property
    def sign(self):
        return -1 if self.mm < 0 else 1


class PLC:
    def __init__(self,sock,clock=time.monotonic,sleep=time.sleep):
        self.s=sock
        self.clock,self.sleep=clock,sleep
        self.zero=clock()
        self.tid=100

    def sample(self):
        start=self.clock()
        stamp,t,d=snapshot(self.s,1)
        simulated=self.clock is not time.monotonic
        ts=(self.clock() if simulated else t)-self.zero
        x=bits(self.s,2,0x6000,7,8)
        tx=self.clock()-self.zero
        xstamp="SIM" if simulated else datetime.now().astimezone().isoformat(timespec="milliseconds")
        m=bits(self.s,1,10,42,9)
        mode=bits(self.s,1,500,2,10)
        busy=bits(self.s,1,0x4000+460,1,11)[0]
        block=read_words(self.s,12,1,502,12)
        zones={}
        for addr in (502,504,510,512):
            low,high=struct.unpack_from(">HH",block,2*(addr-502))
            zones[f'D{addr}']=low+65536*high
        if not all(math.isfinite(v) for v in d.values()):
            raise ValueError("寄存器数值异常")
        return dict(pc_time="SIM" if simulated else stamp,t_s=ts,x_time_s=tx,x_pc_time=xstamp,read_ms=(self.clock()-start)*1000,
                    **{f'D{i}':d[i] for i in FIELDS},
                    **{f'X{i}':v for i,v in enumerate(x)},
                    **{f'M{i}':m[i-10] for i in (10,11,12,13,20,21,50,51)},
                    M500=mode[0],M501=mode[1],SM460=busy,**zones)

    def write(self,key,value,*,start_task=None,cancel=None):
        if key=='M11' and value==1:
            if type(start_task) is not Task:
                raise ValueError("禁止无任务启动")
            start_task.__post_init__()
            now=self.sample()
            verify(now)
            if now['D502']!=start_task.hz or now['M500']!=int(start_task.sign<0):
                raise RuntimeError("启动前频率或方向不匹配")
            if cancel is None or cancel.is_set():
                raise RuntimeError("已取消启动")
        if key in ('M11','M12','M500') and value in (0,1):
            pdu=struct.pack('>BHH',5,int(key[1:]),65280 if value else 0)
            expected=pdu
        elif key=='D502' and type(value) is int and 201<=value<=TRIAL_HZ:
            hz_check(value,MIN_K)
            pdu=struct.pack('>BHHBHH',16,502,2,4,value,0)
            expected=pdu[:5]
        else:
            raise ValueError("不允许的写操作")
        self.tid+=1
        sent=self.clock()
        self.s.sendall(struct.pack('>HHHB',self.tid,0,len(pdu)+1,1)+pdu)
        header=receive(self.s,7)
        if header!=struct.pack('>HHHB',self.tid,0,len(expected)+1,1) or receive(self.s,len(expected))!=expected:
            raise ConnectionError("写应答不匹配，状态未知")
        return sent


def connect():
    return PLC(socket.create_connection((IP,502),timeout=.25))


def interlocks(r):
    return [k for k in ('X1','X2','M10','M13','M50','M51','M501','D200') if r[k]]


def idle(r):
    return not any(r[k] for k in ('M11','M12','M21','D202','SM460','D1200','D1000'))


def speed_guard(r):
    for key in ('D502','D504','D510','D512','D506'):
        hz_check(r[key],MIN_K)
        if key!='D506' and not 0<=r[key]<=TRIAL_HZ:
            raise RuntimeError(f"{key}={r[key]} 超出分区调试频率 0–{TRIAL_HZ} Hz")
        if key=='D506' and r['M21'] and abs(r[key])>TRIAL_HZ:
            raise RuntimeError("运行指令超过调试频率")
    for key in ('D1200','D2000','D2002'):
        speed_check(r[key])
    for key in ('D1000','D1002'):
        speed_check(r[key]*2.4765)


def verify(r):
    speed_guard(r)
    blocked=interlocks(r)+[k for k in ('X3','X4','X5','X6') if r[k]]
    if blocked or not idle(r) or r['read_ms']>100:
        raise RuntimeError("禁止启动：请核对静止状态、报警、急停、区段、延迟和控制位 "+','.join(blocked))
    if not 201<=r['D502']<=TRIAL_HZ:
        raise RuntimeError("原 D502 不在可恢复的调试范围，拒绝改写")


class Session:
    def __init__(self,plc,task,stop=None,notify=None,save_original=None):
        self.p=plc
        self.task=task
        self.stop=stop or Event()
        self.notify=notify or (lambda r:None)
        self.rows=[]
        self.log=[]
        self.result={}
        self.pending=False
        self.changed={}
        self.old={}
        self.stopped=False
        self.save_original=save_original

    def get(self,phase):
        row=self.p.sample()
        row['phase']=phase
        self.rows.append(row)
        self.notify(row.copy())
        return row

    def put(self,k,v):
        self.log.append([self.p.clock()-self.p.zero,k,v,'未确认'])
        sent=self.p.write(k,v,start_task=self.task if k=='M11' and v else None,cancel=self.stop)
        self.log[-1][0]=sent-self.p.zero
        self.log[-1][-1]='已应答'
        return sent

    def preflight(self):
        first=None
        for i in range(4):
            r=self.get('预检')
            verify(r)
            if first and any(r[k]!=first[k] for k in ('D100','D502','M500')):
                raise RuntimeError("预检期间位置或参数变化")
            first=r
            if i<3:self.p.sleep(.08)
        return r

    def request_stop(self):
        # M12 first, no replay of start even on an ambiguous response.
        first_error=None
        for k,v in [('M12',1),('M11',0)]:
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
            if idle(r) and last==r['D100']:
                stable+=1
                if stable>=5:
                    self.stopped=True
                    self.pending=False
                    return r
            else:
                stable=0
            last=r['D100']
            self.p.sleep(PERIOD)
        raise RuntimeError("未确认停止，请立即现场确认")

    def restore(self):
        if not self.changed:return
        r=self.get('恢复前')
        if not idle(r) or interlocks(r) or any(r[k]!=v for k,v in self.changed.items()):
            raise RuntimeError("现场状态或参数改变，未恢复，核对 D502/M500")
        for k in reversed(self.changed):
            self.put(k,self.old[k])
        r=self.get('恢复后')
        if any(r[k]!=self.old[k] for k in self.changed):
            raise RuntimeError("参数恢复校验失败")

    def run(self):
        p,a=self.p,self.task
        a.__post_init__()
        r=self.preflight()
        self.old={k:r[k] for k in ('D502','M500')}
        if self.save_original:self.save_original(self.old)
        desired={'D502':a.hz,'M500':int(a.sign<0)}
        if self.stop.is_set():raise RuntimeError("已取消")
        try:
            for key,v in desired.items():
                if v!=r[key]:
                    self.changed[key]=v
                    self.put(key,v)
            r=self.get('启动前')
            verify(r)
            initial_pos=r['D100']
            if self.stop.is_set() or any(r[k]!=v for k,v in desired.items()):
                raise RuntimeError("取消或参数回读不符")
            self.pending=True
            start=self.put('M11',1)
            released=seen=False
            previous=0
            last_progress=start
            due=start
            while True:
                if self.stop.is_set():raise RuntimeError("手动停止")
                r=self.get('运动')
                speed_guard(r)
                now=p.clock()
                elapsed=now-start
                if interlocks(r) or r['M12'] or any(r[f'X{i}'] for i in range(3,7)):
                    raise RuntimeError("联锁、现场停止或变速区触发")
                if any(r[k]!=v for k,v in desired.items()) or r['read_ms']>100 or now-due>.15:
                    raise RuntimeError("设置发生变化或通信超时")
                active=r['M21'] and r['D202']==10
                if not released and elapsed>=.08:
                    self.put('M11',0)
                    released=True
                if active:
                    if seen:
                        prior=self.rows[-2]
                        dt=r['t_s']-prior['t_s']
                        if dt<=0:raise RuntimeError("采样时间异常")
                        hz_check((r['D100']-prior['D100'])/dt,a.k)
                    # D100 is sampled before the mode bits and may still be from the previous run.
                    if not seen and elapsed<.08 and initial_pos and r['D100']==initial_pos:
                        due+=PERIOD
                        p.sleep(max(0,due-p.clock()))
                        continue
                    if r['D506']!=a.hz*a.sign:
                        raise RuntimeError("指令速度或方向不符")
                    pos=r['D100']*a.sign
                    if pos<previous or pos>a.hz*(elapsed+.12)+5:
                        raise RuntimeError("位置反向、突跳或清零")
                    if pos>previous:last_progress=now
                    previous=pos
                    seen=True
                    if now-last_progress>.4:raise RuntimeError("位置未更新")
                    if pos>=a.target-a.hz*a.lead or elapsed>=a.seconds-a.lead:
                        break
                elif seen or elapsed>.4:
                    raise RuntimeError("启动未确认或提前退出")
                due+=PERIOD
                p.sleep(max(0,due-p.clock()))
            sent=p.clock()-start
            end=self.finish()
            if interlocks(end) or any(interlocks(x) for x in self.rows if x['phase']=='停车确认'):
                raise RuntimeError("停车期间联锁触发，位置无效")
            active_rows=[x for x in self.rows if x['phase'] in ('运动','停车确认')]
            first=next(x for x in active_rows if x['D202']==10)
            last=next(x for x in active_rows if x['t_s']>=first['t_s'] and x['D100']==end['D100'])
            mm=end['D100']/a.k
            self.result=dict(position_mm=mm,error_mm=mm-a.mm,stop_request_s=sent,
                             pulse_window_s=last['t_s']-first['t_s'],
                             time_error_s=last['t_s']-first['t_s']-a.seconds)
        finally:
            if self.pending:
                try:self.finish()
                except Exception as exc:
                    raise RuntimeError("停车未确认，请立即现场处置！断线可能持续运行，检查 M11/M12、D502、M500") from exc
            self.restore()
        return self.result
