"""In-memory PLC for S1/S4 protocol tests. All positions here are synthetic."""
from rail_studio import track
from rail_studio.limits import MIN_HZ, PLC_MAX_HZ, PLC_CURVE_HZ, NOMINAL


class TrackSim:
    def __init__(self):
        self.request = [0]*8
        self.state = track.READY
        self.latch = (0,)*6
        self.sensor = self.events = self.fault = 0
        self.beat = self.last_beat = 0
        self.pulses = 0.
        self.last_tick = None
        self.straight_start = 0
        self.straight_limit = int(3150*NOMINAL)
        self.locked_limit = None
        self.sign = 1
        self.straight = self.curve = 0
        self.automatic = True
        self.prior = set()
        self.scan = 0

    def words(self):
        return [*track.MAGIC,self.state,*self.latch,self.sensor,self.events,self.fault,
                self.scan,*track.words(PLC_MAX_HZ),*track.words(PLC_CURVE_HZ),
                *track.words(self.straight_limit),*self.request]

    def fail(self,code):
        self.state,self.fault = track.FAULT,code
        return 0

    def step(self,dev,running):
        self.scan=(self.scan+1)%32768
        t=dev.t
        req=self.request
        if not any(req) and not running and self.state!=track.FAULT:
            self.state=track.READY
            self.latch=(0,)*6
            self.sensor=self.events=0
            return 0
        if self.state==track.FAULT:return 0
        straight=req[0]+65536*req[1]
        curve=req[2]+65536*req[3]
        latch=(req[5],req[4],*req[:4])
        if (not MIN_HZ<=curve<=min(PLC_CURVE_HZ,straight) or straight>PLC_MAX_HZ
                or req[4]!=dev.m[500] or not req[5] or req[7]!=1):
            return self.fail(1)
        if self.state==track.READY:
            if running:return self.fail(1)
            self.state,self.latch=track.ARMED,latch
            self.locked_limit=self.straight_limit
            self.straight,self.curve=straight,curve
            self.sign=-1 if req[4] else 1
            self.beat,self.last_beat=req[6],t
        if self.latch!=latch or self.locked_limit!=self.straight_limit:return self.fail(2)
        if self.state==track.FINISHED:
            return self.fail(2) if running else 0
        if req[6]!=self.beat:
            self.beat,self.last_beat=req[6],t
        if t-self.last_beat>=.25:return self.fail(3)
        if not running:
            if self.state!=track.ARMED:self.state=track.FINISHED
            return 0
        if self.state==track.ARMED:
            self.state=track.SEEK
            self.pulses=0.
            self.last_tick=t
            self.prior=set()
        self.pulses+=(t-self.last_tick)*(self.straight if self.state==track.STRAIGHT else self.curve)
        self.last_tick=t
        entry,exit=track.gates(self.sign)
        if self.automatic:
            # Start 10 mm before the exit marker. The 100 mm curve is illustrative.
            position=(self.pulses/NOMINAL-10)%3151
            mid=(3,4) if self.sign>0 else (4,3)
            for sensor,offset in zip((exit,*mid,entry),(0,1300,1800,3051)):
                dev.x[sensor]=int(0<=position-offset<10)
        pins={n for n in (5,6) if dev.x.get(n)}
        edges=pins-self.prior
        self.prior=pins
        if len(pins)>1:return self.fail(4)
        if self.state==track.STRAIGHT and self.pulses-self.straight_start>=self.straight_limit:
            return self.fail(6)
        if edges:
            pin=next(iter(edges))
            if self.sensor==pin:return self.fail(5)
            self.sensor=pin
            self.events=(self.events+1)%32768
            self.state=track.CURVE if pin==entry else track.STRAIGHT
            if pin==exit:self.straight_start=self.pulses
        return self.sign*(self.straight if self.state==track.STRAIGHT else self.curve)
