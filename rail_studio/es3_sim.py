"""In-memory ES3 test double. No sockets, no physical plant model."""
import struct
import math
from rail_studio.original_control import PLC


class Simulator:
    def __init__(self,rate=0,delay=.05):
        self.t=0.
        self.rate=rate
        self.delay=delay
        self.m={500:0,20:1}
        self.x={}
        self.d={502:2624,506:2624,100:0}
        self.started=None
        self.end=None
        self.writes=[]
        self.buf=b''
        self.hook=lambda s:None
        self.drop=False

    def sleep(self,dt):
        self.t+=dt
        if self.rate and dt:
            import time
            time.sleep(dt*self.rate)
        self.hook(self)

    def plc(self):
        return PLC(self,lambda:self.t,self.sleep)

    def update(self):
        running=self.started is not None and (self.end is None or self.t<self.end)
        self.m[21]=int(running)
        self.d[202]=10 if running else 0
        self.d[0]=4 if running else 3
        if self.started is not None:
            elapsed=max(0,min(self.t,self.end if self.end is not None else self.t)-self.started)
            self.d[100]=round(elapsed*self.d[506])
        v=self.d[506]/52.493 if running else 0.
        self.d.update({1000:round(v/2.4765),1002:v/2.4765,1200:v,2000:abs(v),2002:self.d[506]/52.493})

    def sendall(self,b):
        if self.drop: raise ConnectionError("模拟断线")
        tid,proto,n,unit,fc,addr,count=struct.unpack('>HHHBBHH',b[:12])
        assert unit==1 and proto==0 and n==len(b)-6
        self.sleep(.001)
        self.update()
        if fc in (1,2):
            source=self.m if fc==1 else self.x
            if fc==2: addr-=0x6000
            if addr==0x4000+460: source={addr:self.m[21]}
            mask=sum(source.get(addr+i,0)<<i for i in range(count))
            size=math.ceil(count/8)
            pdu=bytes([fc,size])+mask.to_bytes(size,'little')
        elif fc==3:
            regs={}
            for a,v in self.d.items():
                raw=struct.pack('<f' if isinstance(v,float) else '<i',v)
                regs[a],regs[a+1]=struct.unpack('<HH',raw)
            pdu=bytes([3,count*2])+b''.join(struct.pack('>H',regs.get(a,0)) for a in range(addr,addr+count))
        elif fc==5:
            assert addr in (11,12,500) and count in (0,65280)
            v=int(bool(count))
            if v and not self.m.get(addr):
                if addr==11:
                    self.started=self.t
                    self.end=None
                    self.d[506]=self.d[502]*(-1 if self.m.get(500) else 1)
                if addr==12 and self.end is None:self.end=self.t+self.delay
            self.m[addr]=v
            self.writes.append(('M'+str(addr),v))
            pdu=b[7:]
        else:
            assert fc==16 and addr==502 and count==2 and b[12]==4
            lo,hi=struct.unpack('>HH',b[13:])
            self.d[502]=lo+hi*65536
            self.writes.append(('D502',self.d[502]))
            pdu=b[7:12]
        self.buf=struct.pack('>HHHB',tid,0,len(pdu)+1,unit)+pdu

    def recv(self,n):
        out,self.buf=self.buf[:n],self.buf[n:]
        return out
