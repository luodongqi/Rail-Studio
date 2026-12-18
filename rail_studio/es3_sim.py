"""In-memory ES3 test double. No sockets, no physical plant model."""
import struct
import math
from rail_studio.original_control import PLC, ZONE_ADDRS
from rail_studio.limits import NOMINAL
from rail_studio import track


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
        self.ring=False
        self.selector=None
        self.map_zones=False

    def _init_mapping(self):
        # Illustrative track. Wall-side positive travel goes S4 -> S3 -> S2 -> S1.
        sign=-1 if self.m.get(500) else 1
        pins=(6,3,4,5) if sign>0 else (5,4,3,6)
        lengths=(1211,480,1360,100) if sign>0 else (1360,480,1211,100)
        self.map_sign=sign
        self.map_initial=self.d[502]
        self.map_legs=[]
        for pin,mm in zip(pins,lengths):
            addr={pins[0]:504,3:510,4:512,pins[3]:502}[pin]
            pulses=mm*NOMINAL
            self.map_legs.append((pin,self.d[addr],pulses))

    def _mapped_position(self,elapsed,running):
        # Integrate each zone independently, including the two intermediate
        # switches. A later restore must not rescale the final pulse count.
        for pin in (3,4,5,6):self.x[pin]=0
        hz=self.map_initial
        first=10*NOMINAL
        pos=elapsed*hz
        if pos>=first:
            laps,t=divmod(elapsed-first/hz,sum(p/f for _,f,p in self.map_legs))
            pos=first+laps*sum(p for _,_,p in self.map_legs)
            for pin,hz,length in self.map_legs:
                if t<length/hz:
                    pos+=t*hz
                    self.x[pin]=int(running and t*hz<10*NOMINAL)
                    break
                pos+=length
                t-=length/hz
        self.d[506]=self.map_sign*hz
        self.d[100]=self.map_sign*round(pos)

    def sleep(self,dt):
        end=self.t+dt
        if self.rate and dt:
            import time
            time.sleep(dt*self.rate)
        # Keep scanning inputs between host requests, including the M12 hold.
        if self.selector and self.started is not None:
            while self.t+.001<end:
                self.t+=.001
                self.update()
        self.t=end
        self.hook(self)
        if self.selector:self.update()

    def plc(self):
        return PLC(self,lambda:self.t,self.sleep)

    def update(self):
        running=self.started is not None and (self.end is None or self.t<self.end)
        self.m[21]=int(running)
        self.d[202]=10 if running else 0
        self.d[0]=4 if running else 3
        if self.selector:
            self.d[506]=self.selector.step(self,running)
            if self.selector.state==track.FAULT:
                running=False
                self.m[21]=self.d[202]=0
                self.d[0]=3
            if self.started is not None:
                self.d[100]=self.selector.sign*round(self.selector.pulses)
        elif self.started is not None:
            elapsed=max(0,min(self.t,self.end if self.end is not None else self.t)-self.started)
            if self.map_zones:
                self._mapped_position(elapsed,running)
            elif self.ring:
                # Synthetic cycle, not a model of the installation's geometry.
                laps,phase=divmod(elapsed,4.)
                curve,straight=self.d[502],self.d[504]
                sign=-1 if self.m.get(500) else 1
                self.d[506]=sign*(curve if phase<1 else straight)
                self.d[100]=sign*round(laps*(curve+3*straight)+min(1,phase)*curve+max(0,phase-1)*straight)
                self.x[5 if sign>0 else 6]=int(running and laps>0 and phase<.1)
                self.x[6 if sign>0 else 5]=int(running and 1<=phase<1.1)
            else:
                self.d[100]=round(elapsed*self.d[506])
        if self.map_zones and not running:
            # D202=0 reloads the signed starting setpoint independent of X5/X6.
            self.d[506]=self.d[502]*(-1 if self.m.get(500) else 1)
        # The installed FLT converts whole rpm from D1000 into D1002.
        command=self.d[506]/NOMINAL
        rpm=round(command/2.4765) if running else 0
        self.d.update({1000:rpm,1002:float(rpm),1200:rpm*2.4765,
                       2000:abs(rpm)*2.4765,2002:command})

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
            if self.selector:
                regs.update(enumerate(self.selector.words(),track.STATUS))
            for a,v in self.d.items():
                raw=struct.pack('<f' if isinstance(v,float) else '<i',v)
                regs[a],regs[a+1]=struct.unpack('<HH',raw)
            pdu=bytes([3,count*2])+b''.join(struct.pack('>H',regs.get(a,0)) for a in range(addr,addr+count))
        elif fc==5:
            assert addr in (11,12,500) and count in (0,65280)
            v=int(bool(count))
            if v and not self.m.get(addr):
                if addr==11:
                    if self.map_zones:self._init_mapping()
                    self.started=self.t
                    self.end=None
                    self.d[506]=self.d[502]*(-1 if self.m.get(500) else 1)
                if addr==12 and self.end is None:self.end=self.t+self.delay
            self.m[addr]=v
            self.writes.append(('M'+str(addr),v))
            pdu=b[7:]
        elif fc==16 and self.selector and addr in (track.REQUEST,track.REQUEST+6):
            assert (addr,count) in ((track.REQUEST,8),(track.REQUEST+6,1))
            offset=addr-track.REQUEST
            self.selector.request[offset:offset+count]=struct.unpack_from(">"+str(count)+"H",b,13)
            self.writes.append((f'D{addr}',tuple(self.selector.request)))
            pdu=b[7:12]
        else:
            assert fc==16 and addr in ZONE_ADDRS and count==2 and b[12]==4
            lo,hi=struct.unpack('>HH',b[13:])
            self.d[addr]=lo+hi*65536
            self.writes.append((f'D{addr}',self.d[addr]))
            pdu=b[7:12]
        self.buf=struct.pack('>HHHB',tid,0,len(pdu)+1,unit)+pdu

    def recv(self,n):
        out,self.buf=self.buf[:n],self.buf[n:]
        return out
