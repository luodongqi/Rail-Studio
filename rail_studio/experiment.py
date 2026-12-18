"""环轨实验记录。record 只读，demo 为离线运动，均生成 CSV 和本地 HTML。"""
import argparse
from html import escape
import csv
import json
import math
import socket
import struct
import time
from datetime import datetime, timedelta
from pathlib import Path
from rail_studio.rail import plan, snapshot, receive
from rail_studio.calibration import NOMINAL, Store
from rail_studio.plc_link import ReadCycle, open_socket

SENSORS = ["原点", "伺服报警", "急停", "A 变速", "B 变速", "正向减速", "正向加速"]


def bits(sock, fc, base, count, tid):
    if fc not in (1, 2):
        raise ValueError("仅允许读位")
    sock.sendall(struct.pack(">HHHBBHH", tid, 0, 6, 1, fc, base, count))
    n = (count+7)//8
    header = receive(sock, 7)
    if header != struct.pack(">HHHB", tid, 0, n+3, 1):
        raise ValueError("位读取响应异常，结束记录")
    data = receive(sock, n+2)
    if data[:2] != bytes([fc,n]):
        raise ValueError(f"FC{fc} 响应异常 {data.hex()}")
    return [(data[2+i//8] >> (i%8)) & 1 for i in range(count)]


def live(duration, period, stop=None):
    with open_socket(timeout=1) as sock:
        start = due = time.monotonic()
        while due-start < duration:
            time.sleep(max(0,due-time.monotonic()))
            if stop is not None and stop.is_set():
                break
            before = time.monotonic()
            if before-start >= duration:
                break
            cycle = ReadCycle()
            stamp,tick,v = snapshot(sock,1,cycle)
            x = cycle.read("X0–X6",bits,sock,2,0x6000,7,8)
            tx = time.monotonic()
            xstamp = datetime.now().astimezone().isoformat(timespec="milliseconds")
            m = cycle.read("M20–M21",bits,sock,1,20,2,9)
            end = time.monotonic()
            if not all(math.isfinite(a) for a in v.values()):
                raise ValueError("出现非有限寄存器值")
            yield dict(pc_time=stamp,t_s=tick-start,x_time_s=tx-start,x_pc_time=xstamp,read_ms=(end-before)*1000,
                       slow_read=cycle.slowest,slow_ms=cycle.ms,
                       **{f"D{k}":a for k,a in v.items()}, M20=m[0],M21=m[1],
                       **{f"X{i}":a for i,a in enumerate(x)})
            due += period
            if due < end:
                due = end + period


class Move:
    def __init__(self, distance, seconds, ramp, vmax, amax, k):
        self.distance,self.peak,self.accel,self.pulses = plan(distance,seconds,ramp,vmax,amax,k)
        self.duration,self.ramp,self.k = seconds,ramp,k

    def at(self,t):
        r,T,v = self.ramp,self.duration,self.peak
        if t <= 0:
            return 0.,0.
        if t >= T:
            return self.distance,0.
        if t < r:
            return v*t*t/(2*r),v*t/r
        if t <= T-r:
            return v*(t-r/2),v
        return self.distance-v*(T-t)**2/(2*r),v*(T-t)/r


def demo(move,period):
    T = move.duration
    for j in range(math.ceil((T+1)/period)+1):
        t = j*period
        u = t-.5
        p,v = move.at(u)
        _,fb = move.at(u-.04)
        active = int(0<=u<T)
        progress = p/move.distance
        x = [int(progress<.01),0,0]+[int(a<=progress<a+.04) for a in (.2,.45,.65,.85)]
        yield dict(pc_time="SIM",t_s=t,x_time_s=t,read_ms=0,D100=round(p*move.k),
                   D506=round(v*move.k),D1000=round(fb/2.4765),D1002=fb/2.4765,
                   D1200=fb,D2000=abs(fb),D2002=v,D0=4 if active else 3,D200=0,
                   D202=10*active,M20=1,M21=active,**{f"X{i}":a for i,a in enumerate(x)})


def enrich(r,prev,k,period):
    pulse = r["D100"]
    segment = prev["segment"] if prev else 0
    gap = ""
    if prev:
        dt = r["t_s"]-prev["t_s"]
        if dt<=0 or dt>period*2.5:
            gap="采样间隔异常"
        elif r["X2"] != prev["X2"] or r["X1"] != prev["X1"]:
            gap="急停或报警输入切换"
        elif (r["D202"] and not prev["D202"]) or bool(r["D200"])!=bool(prev["D200"]):
            gap="自动启动或复位切换"
        elif prev.get('await_zero') and r['D202']==10:
            gap="启动后等待位置刷新"
        elif (not pulse and prev["D100"]) or abs(pulse-prev["D100"])>=2**31:
            gap="疑似清零或溢出"
    if gap:
        segment+=1
    delta = pulse-prev["D100"] if prev and not gap else None
    stamp=r.get('pc_time','SIM')
    sim=stamp=='SIM'
    if not sim:
        pc=datetime.fromisoformat(stamp)
        if pc.tzinfo is None:raise ValueError("采样时钟缺少时区")
        if not r.get('x_pc_time'):
            r['x_pc_time']=(pc+timedelta(seconds=r['x_time_s']-r['t_s'])).isoformat(timespec='milliseconds')
    else:
        r['x_pc_time']='SIM'
    # The installed automatic POU resets SR460. D100 can lag D202 by one scan.
    initial=0
    await_zero=False
    if gap in ('自动启动或复位切换','启动后等待位置刷新') and r['D202']==10 and r['M21'] and not r['D200']:
        if pulse and pulse==prev['D100'] and not prev.get('await_zero'):
            await_zero=True
        elif pulse*r['D506']>0 and abs(pulse)<=abs(r['D506'])*(dt+period)+2:
            initial=pulse
    increment=initial if gap else (delta or 0)
    path=(prev['path_pulses'] if prev else 0)+abs(increment)
    offset=(prev['segment_pulses'] if prev and not gap else 0)+increment
    r.update(sample_id=prev['sample_id']+1 if prev else 1,
             unix_ms=None if sim else round(pc.timestamp()*1000),
             x_unix_ms=None if sim else round(datetime.fromisoformat(r['x_pc_time']).timestamp()*1000),
             elapsed_ms=round(r['t_s']*1000,3),interval_ms=round(dt*1000,3) if prev else None,
             initial_pulses=initial,await_zero=await_zero,
             path_pulses=path,path_mm=path/k,segment_pulses=offset,segment_mm=offset/k)
    r.update(segment=segment,boundary=gap,position_mm=pulse/k,
             delta_pulse=delta,delta_mm=None if delta is None else delta/k,
             pulse_speed=None if delta is None else delta/(dt*k),
             auto_cmd=r["D506"]/k if r["M21"] and r["D202"]==10 else None)
    return r


def report(folder,rows,meta):
    payload=json.dumps(rows,ensure_ascii=False,allow_nan=False)
    title = {"replay":"历史实测 · 离线回放","demo":"离线模拟 · 非实测","simulation":"闭环逻辑模拟 · 非实测",
             "control":"PLC 原程序 · 运动试验","check":"PLC 只读预检"}.get(meta["mode"],"PLC 实机只读")
    template=Path(__file__).with_name("report.html").read_text(encoding="utf-8-sig")
    html=template.replace("@TITLE@",title).replace("@INFO@",escape(meta["info"])).replace("@ROWS@",payload)
    (folder/"index.html").write_text(html,encoding="utf-8")


def record(source,mode,k,period,info,root=Path("runs"),on_sample=None,on_folder=None,plot_limit=None,summary=None):
    folder=root/(mode+"_"+datetime.now().strftime("%Y%m%d_%H%M%S_%f"))
    folder.mkdir(parents=True)
    if on_folder:on_folder(folder)
    print(folder.resolve(),flush=True)
    rows=[]
    prev=None
    stride=1
    meta=dict(mode=mode,pulse_per_mm=k,period_s=period,info=info,status="未完成")
    try:
        with (folder/"samples.csv").open("x",encoding="utf-8-sig",newline="") as sf, (folder/"events.csv").open("x",encoding="utf-8-sig",newline="") as ef:
            events=csv.writer(ef)
            events.writerow(["x_time_s","channel","name","event","level","segment","sample_id","x_pc_time","x_unix_ms"])
            for r in source:
                enrich(r,prev,k,period)
                if not prev:
                    writer=csv.DictWriter(sf,fieldnames=list(r))
                    writer.writeheader()
                writer.writerow(r)
                for i,name in enumerate(SENSORS):
                    key=f"X{i}"
                    if not prev or prev[key]!=r[key]:
                        edge="初始" if not prev else ("上升" if r[key] else "下降")
                        events.writerow([r["x_time_s"],key,name,edge,r[key],r["segment"],r["sample_id"],r["x_pc_time"],r["x_unix_ms"]])
                sf.flush()
                ef.flush()
                if (r["sample_id"]-1)%stride==0:
                    rows.append(r)
                    if plot_limit and len(rows)>plot_limit:
                        rows=rows[::2]
                        stride*=2
                old=prev
                prev=r
                if on_sample:on_sample(r.copy())
                if mode=="record" and (not old or int(old["t_s"])!=int(r["t_s"])):
                    print(f'{r["t_s"]:.2f}s  D100={r["D100"]}  D1200={r["D1200"]:.2f}  X2={r["X2"]}  M21={r["M21"]}',flush=True)
        meta["status"]="记录完成" if mode in ("control","simulation","check") else "完成"
    except KeyboardInterrupt:
        meta["status"]="用户停止记录"
    except Exception as exc:
        meta["status"]="中断 "+str(exc)
        raise
    finally:
        if summary:meta["info"]=summary()
        meta["count"]=prev["sample_id"] if prev else 0
        if prev and rows[-1] is not prev:rows.append(prev)
        if stride>1:
            meta["plot_stride"]=stride
            meta["info"]+=f" · 曲线每 {stride} 点显示一次，完整采样见 CSV"
        if rows:
            meta.update(first_sample=rows[0]["pc_time"],last_sample=rows[-1]["pc_time"],
                        path_mm=rows[-1]["path_mm"],segments=rows[-1]["segment"]+1,
                        clock="simulation" if rows[0]["pc_time"]=="SIM" else "PC receive time")
        (folder/"meta.json").write_text(json.dumps(meta,ensure_ascii=False,indent=2),encoding="utf-8")
        if rows:
            meta["info"]+=f' · {len(rows)} 点 · {meta["status"]}'
            report(folder,rows,meta)
    return folder


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("mode",choices=["record","demo"])
    for name,value in dict(seconds=10.,distance=1000.,ramp=1.,vmax=200.,amax=200.,ppm=None,hz=20.).items():
        parser.add_argument("--"+name,type=float,default=value)
    parser.add_argument("--open",action="store_true")
    a=parser.parse_args()
    active=Store().load()
    k=active.k if a.ppm is None else a.ppm
    if a.ppm is None and active.warning:
        print(active.warning)
    if not 0<a.seconds<=3600 or not 1<=a.hz<=20 or not 0<k<1e9:
        parser.error("时长 (0,3600] s，频率 1~20 Hz，标定系数须有效")
    period=1/a.hz
    info=f'{k:.6f} pulse/mm（{active.label if a.ppm is None else "命令行指定"}）'
    if a.mode=="demo":
        move=Move(a.distance,a.seconds,a.ramp,a.vmax,a.amax,k)
        info+=f" · 目标 {a.distance:g} mm / {a.seconds:g} s · 单侧加减速 {a.ramp:g} s"
        source=demo(move,period)
    else:
        info+=" · 录制时长 "+str(a.seconds)+" s"
        source=live(a.seconds,period)
    folder=record(source,a.mode,k,period,info)
    if a.open:
        import webbrowser
        webbrowser.open((folder/"index.html").resolve().as_uri())
