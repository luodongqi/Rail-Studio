"""拟新增的 PLC 远程接口。现场原程序不支持该协议。无自动启动入口。"""
import struct
import time
import secrets
import math
from rail_studio.rail import read_words, receive
from rail_studio.experiment import Move, record
from rail_studio.limits import speed_check

MAGIC = b"RAIL"
VERSION = 1
READY, BUSY, DONE, REJECT, FAULT = range(1,6)


def status(sock):
    data = read_words(sock, 31, 1, 3000, 10)
    magic,version,state,lo,hi,flags,fault,mslo,mshi = struct.unpack(">4s8H",data)
    if magic != MAGIC or version != VERSION:
        raise RuntimeError("PLC 无配套远程程序，禁止写入")
    return state,lo+(hi<<16),flags,fault,mslo+(mshi<<16)


def words(n):
    return (n & 65535,(n>>16)&65535)


def write_packet(sock,addr,values):
    if hasattr(sock,'fileno'):
        raise RuntimeError("旧协议已停用，仅供内存测试")
    if (addr,len(values)) not in ((3020,9),(3030,3)):
        raise ValueError("命令区范围错误")
    n=len(values)
    frame=struct.pack(">HHHBBHHB",32,0,7+n*2,1,16,addr,n,n*2)
    sock.sendall(frame+struct.pack(">"+str(n)+"H",*values))
    if receive(sock,7)!=struct.pack(">HHHB",32,0,6,1):
        raise ConnectionError("写响应异常，执行状态未知，禁止重发")
    if receive(sock,5)!=struct.pack(">BHH",16,addr,n):
        raise ConnectionError("命令应答不匹配，禁止重发")


def execute(sock,move,rows,clock=time.monotonic):
    """rows 须为同一轴的实时采集迭代器。失联由 PLC 看门狗停轴。"""
    T=round(move.duration*1000)
    r=round(move.ramp*1000)
    if not 1<=r<=T/2 or T>3600000 or not move.pulses:
        raise ValueError("时间或脉冲数无效")
    speed_check(move.peak)
    speed_check(move.pulses*1000/(move.k*(T-r)))
    state,previous,flags,fault,_=status(sock)
    if state!=READY or flags!=15 or fault:
        raise RuntimeError("轴未就绪或远程未授权")
    seq=1+secrets.randbelow(0xfffffffe)
    if seq==previous:
        seq+=1
    started=False
    ack=False
    heartbeat=0
    for row in rows:
        if row["X1"] or row["X2"] or not row["M20"] or row["D200"] or row["D202"] or row["M21"]:
            raise RuntimeError("现场联锁或本地流程占用，中止")
        if not started:
            start=clock()
            write_packet(sock,3020,(*words(seq),*words(move.pulses),*words(T),*words(r),1))
            started=True
        state,echo,flags,fault,elapsed=status(sock)
        now=clock()
        if state in (FAULT,REJECT) or fault or flags!=15:
            raise RuntimeError(f"PLC 拒绝或故障 {fault}")
        if echo==seq and state==DONE:
            yield dict(row,sequence=seq,remote_state=state,elapsed_ms=elapsed)
            return
        if echo==seq and state==BUSY:
            ack=True
        elif ack or state!=READY or echo!=previous:
            raise RuntimeError("应答序号或状态异常")
        if now-start>move.duration+1 or (not ack and now-start>.5):
            raise TimeoutError("超时，停止心跳，不重发")
        heartbeat=(heartbeat+1)%65536
        write_packet(sock,3030,(*words(seq),heartbeat))
        yield dict(row,sequence=seq,remote_state=state,elapsed_ms=elapsed)
    raise RuntimeError("采样提前结束，未确认完成")
