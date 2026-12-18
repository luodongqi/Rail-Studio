"""DVP32ES3 只读监视与离线对称梯形轨迹计算。仅用 Python 标准库。"""
import math
import socket
import struct
import time
import csv
from datetime import datetime
from pathlib import Path
from rail_studio.limits import speed_check
from rail_studio.plc_link import ReadCycle


def plan(distance, duration, ramp, vmax, amax, ppm=None):
    if not all(map(math.isfinite, [distance, duration, ramp, vmax, amax])) or min(duration, ramp, vmax, amax) <= 0 or distance == 0 or 2*ramp > duration:
        raise ValueError("距离非零，时间和限值须为正，单侧加速时间不超过总时间一半")
    speed_check(distance/(duration-ramp))
    pulses = None
    if ppm is not None:
        if not math.isfinite(ppm) or ppm <= 0:
            raise ValueError("标定值须为正")
        pulses = round(distance*ppm)
        if not 0 < abs(pulses) <= 2147483647:
            raise ValueError("脉冲数为零或超出有符号双字范围")
        distance = pulses/ppm
    peak = distance/(duration-ramp)
    speed_check(peak)
    accel = abs(peak)/ramp
    if abs(peak) > vmax or accel > amax:
        raise ValueError(f"当前曲线超限，需峰速 {abs(peak):.4f} mm/s，加速度 {accel:.4f} mm/s²")
    return distance, peak, accel, pulses


def receive(sock, n):
    data = bytearray()
    while len(data) < n:
        block = sock.recv(n-len(data))
        if not block:
            raise ConnectionError("PLC 断开连接")
        data.extend(block)
    return data


def read_words(sock, tid, unit, address, count):
    sock.sendall(struct.pack(">HHHBBHH", tid, 0, 6, unit, 3, address, count))
    t, proto, size, u = struct.unpack(">HHHB", receive(sock, 7))
    if (t, proto, u) != (tid, 0, unit) or size not in (3, 3+2*count):
        raise ValueError("Modbus 响应头异常")
    data = receive(sock, size-1)
    if data[0] == 0x83:
        raise ValueError(f"D{address} 异常码 {data[1]}")
    if data[:2] != bytes([3, count*2]) or len(data) != 2+2*count:
        raise ValueError("读取长度或功能码异常")
    return data[2:]


fields = {0:("i","设备状态"),100:("i","轴指令位置 / pulse"),200:("i","复位步骤"),
          202:("i","自动步骤"),506:("i","自动速度指令 / pulse/s"),1000:("h","转速原始值（来源待核）"),
          1002:("f","转速浮点值（来源待核）"),1200:("f","程序计算线速度 / mm/s"),
          2000:("f","程序计算速率 / mm/s"),2002:("f","程序换算设定值")}


def snapshot(sock, unit, cycle=None):
    cycle = cycle or ReadCycle()
    values = {}
    for tid, (addr, n) in enumerate([(100,2),(506,2),(1000,4),(1200,2),(2000,4),(0,2),(200,4)],1):
        buf = cycle.read(f"D{addr}", read_words, sock, tid, unit, addr, n)
        if addr == 100:
            stamp = datetime.now().astimezone().isoformat(timespec="milliseconds")
            tick = time.monotonic()
        for d,(fmt,_) in fields.items():
            if addr <= d < addr+n:
                j = (d-addr)*2
                raw = buf[j:j+2] if fmt == 'h' else buf[j+2:j+4]+buf[j:j+2]
                values[d] = struct.unpack(">"+fmt, raw)[0]
    return stamp, tick, values


def main():
    from rail_studio.calibration import Store
    import tkinter as tk
    from tkinter import ttk
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from queue import SimpleQueue
    root = tk.Tk()
    root.title("环形导轨   |   DVP32ES3   ·   只读监测与离线规划")
    box = ttk.Frame(root, padding=18)
    box.pack()
    def label(s,r,c,span=1):
        obj = ttk.Label(box,text=s)
        obj.grid(row=r,column=c,columnspan=span,sticky="w",padx=6,pady=4)
        return obj
    inputs=[]
    active=Store().load()
    for i,(name,value) in enumerate([("距离 mm（可负）",""),("总时间 s",""),("单侧加速时间 s",""),("允许峰速 mm/s",""),("允许加速度 mm/s²",""),("标定 pulse/mm（选填）",""),("PLC IP","192.168.1.5"),("站号","1")]):
        r,c = (i//2 if i<6 else 6),i%2*2
        label(name,r,c)
        entry=ttk.Entry(box,width=18)
        entry.grid(row=r,column=c+1)
        entry.insert(0,str(active.k) if i==5 and active.key else value)
        inputs.append(entry)
    result=label(active.warning or "仅计算，假设起止静止、对称加减速，不含通信和稳定时间。",4,0,4)
    def compute():
        try:
            d,v,a,p=plan(*(float(x.get()) for x in inputs[:5]),float(inputs[5].get()) if inputs[5].get() else None)
            result.config(text=f"距离 {d:.5g} mm   峰速 {v:.5g} mm/s   加速度 {a:.5g} mm/s²   脉冲 {p if p else '未标定'}")
        except (ValueError,OverflowError) as e:
            result.config(text=str(e))
    ttk.Button(box,text="离线计算",command=compute).grid(row=3,column=0)
    label("只读 Modbus TCP · 502   |   D100 可能被清零，不能直接当作全局坐标。",5,0,4)
    rows={d:label("—",8+i,2,2) for i,d in enumerate(fields)}
    for i,(d,(_,name)) in enumerate(fields.items()):
        label(f"D{d}   {name}",8+i,0,2)
    state=label("未连接",18,0,4)
    pool=ThreadPoolExecutor(1)
    events=SimpleQueue()
    stop=Event()
    def monitor(ip,unit):
        try:
            if not 0<=unit<=255:
                raise ValueError("站号超范围")
            folder=Path(__file__).resolve().parents[1]/"runs"
            folder.mkdir(exist_ok=True)
            path=folder/datetime.now().strftime("rail_%Y%m%d_%H%M%S_%f.csv")
            with socket.create_connection((ip,502),timeout=1) as sock, path.open("x",newline="",encoding="utf-8-sig") as f:
                writer=csv.writer(f)
                writer.writerow(["D100_pc_time","monotonic_s","read_ms"]+[f"D{d}" for d in fields])
                while not stop.is_set():
                    start=time.monotonic()
                    stamp,tick,values=snapshot(sock,unit)
                    writer.writerow([stamp,tick,round((time.monotonic()-start)*1000,2)]+[values[d] for d in fields])
                    f.flush()
                    events.put((stamp+"   "+path.name,values))
                    stop.wait(.25)
            events.put(("已停止",None))
        except Exception as e:
            events.put(("读取中断 "+str(e),None))
    def connect():
        try:
            unit=int(inputs[7].get())
        except ValueError:
            state.config(text="站号须为整数")
            return
        stop.clear()
        button.config(state="disabled")
        state.config(text="连接中…")
        pool.submit(monitor,inputs[6].get().strip(),unit)
    button=ttk.Button(box,text="开始只读记录",command=connect)
    button.grid(row=7,column=0)
    ttk.Button(box,text="停止记录",command=stop.set).grid(row=7,column=1)
    def poll():
        while not events.empty():
            msg,values=events.get()
            state.config(text=msg)
            for d,row in rows.items():
                row.config(text=str(values[d]) if values else "—")
            if values is None:
                button.config(state="normal")
        root.after(100,poll)
    root.protocol("WM_DELETE_WINDOW",lambda:(stop.set(),root.destroy()))
    poll()
    root.mainloop()


if __name__=="__main__":
    main()
