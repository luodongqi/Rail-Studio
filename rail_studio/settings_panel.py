"""Tk form for signed single-section motion. Conversion never contacts the PLC."""
import tkinter as tk
from tkinter import ttk
from rail_studio.limits import PAIRS,DISTANCE,SPEED,TIME,solve
from rail_studio.original_control import Task
from rail_studio.experiment import Move
from rail_studio.calibration import NOMINAL
from decimal import Decimal, InvalidOperation


class Settings:
    def __init__(self,root,k=NOMINAL):
        frame=self.frame=tk.Frame(root,bg='white',padx=14,pady=7)
        frame.pack(fill='x',padx=16,pady=(8,0))
        self.choices=[]
        self.inputs=[]
        self.vars=[]
        self.profile=False
        self.locked=False
        def choice(col,options,width):
            box=ttk.Combobox(frame,values=tuple(options),width=width,state='readonly')
            box.current(0)
            box.grid(row=0,column=col,sticky='w',padx=(0,6))
            box.bind('<<ComboboxSelected>>',self.switch)
            self.choices.append(box)
            return box
        self.pair=choice(0,PAIRS,14)
        self.direction=choice(1,('正向','反向'),7)
        self.distance_unit=choice(2,DISTANCE,7)
        self.speed_unit=choice(3,SPEED,8)
        self.time_unit=choice(4,TIME,5)
        self.presets=ttk.Combobox(frame,values=('100 mm / 5 s','250 mm / 10 s','500 mm / 10 s','1000 mm / 20 s'),state='readonly',width=18)
        self.presets.set('填入示例（不启动）')
        self.presets.grid(row=0,column=5,sticky='e')
        self.presets.bind('<<ComboboxSelected>>',self.load)
        self.choices.append(self.presets)
        self.previous=(0,'mm','mm/s','秒')
        self.labels=[]
        for i,(name,value) in enumerate(zip(('距离','时间 s','速度','系数 pulse/mm','提前量 s','单侧加速 s'),('100','5','20',str(k),'0.05','0.2'))):
            lab=tk.Label(frame,text=name,bg='white',fg='#274158')
            lab.grid(row=1,column=i,sticky='w')
            self.labels.append(lab)
            var=tk.StringVar(value=value)
            self.vars.append(var)
            entry=ttk.Entry(frame,width=12,textvariable=var)
            entry.grid(row=2,column=i,sticky='ew',padx=(0,10))
            frame.columnconfigure(i,weight=1)
            self.inputs.append(entry)
        self.hint=tk.Label(frame,anchor='w',bg='white',fg='#176256',wraplength=765,justify='left')
        self.hint.grid(row=3,column=0,columnspan=6,sticky='w',pady=(5,0))
        for v in self.vars:v.trace_add('write',self.refresh)
        self.refresh()

    def switch(self,*_):
        old,du,su,tu=self.previous
        new=self.pair.current()
        if old!=new:
            # Carry forward the displayed derived quantity, not an older hidden input.
            self.vars[(2,1,0)[old]].set(self.computed.get().replace('—',''))
        for i,units,was,now in [(0,DISTANCE,du,self.distance_unit.get()),(2,SPEED,su,self.speed_unit.get()),(1,TIME,tu,self.time_unit.get())]:
            if was!=now:
                try:
                    val=Decimal(self.vars[i].get())
                    if not val.is_finite() or abs(val.adjusted())>100:raise InvalidOperation
                    self.vars[i].set(str(val*units[was]/units[now]))
                except InvalidOperation:
                    self.vars[i].set('')
        self.previous=(new,self.distance_unit.get(),self.speed_unit.get(),self.time_unit.get())
        self.refresh()

    def load(self,*_):
        d,t=self.presets.get().split(' / ')
        self.pair.current(0)
        self.distance_unit.current(0)
        self.speed_unit.current(0)
        self.time_unit.current(0)
        self.previous=(0,'mm','mm/s','秒')
        self.vars[0].set(d.split()[0])
        self.vars[1].set(t.split()[0])
        self.vars[2].set(str(float(d.split()[0])/float(t.split()[0])))
        self.refresh()

    def motion(self):
        return solve(self.pair.get(),*[v.get() for v in self.vars[:3]],
                     self.distance_unit.get(),self.speed_unit.get(),self.direction.current()==1,self.time_unit.get())

    def task(self):
        m=self.motion()
        k=float(self.vars[3].get())
        if self.profile:
            if not 1<=m.seconds<=120 or not 45<=k<=60:
                raise ValueError("轨迹规划范围 1–120 s，系数 45–60 pulse/mm")
            return Move(m.mm,m.seconds,float(self.vars[5].get()),3000,1e9,k)
        return Task(m.mm,m.seconds,k,float(self.vars[4].get()))

    def refresh(self,*_):
        self.labels[0].config(text="距离 "+self.distance_unit.get())
        self.labels[1].config(text="时间 "+self.time_unit.get())
        self.labels[2].config(text=("平均速度 " if self.profile else "速度 ")+self.speed_unit.get())
        inactive=(2,1,0)[self.pair.current()]
        for i,e in enumerate(self.inputs):
            e.config(state='disabled' if self.locked or i==inactive or i==(4 if self.profile else 5) else 'normal')
        for box in self.choices:box.config(state='disabled' if self.locked else 'readonly')
        # Blank the unused input visually; never interpret a stale third value.
        entry=self.inputs[inactive]
        for i,e in enumerate(self.inputs):
            if i!=inactive and e.cget('textvariable')!=str(self.vars[i]):
                e.configure(textvariable=self.vars[i])
        if not hasattr(self,'computed'):self.computed=tk.StringVar()
        entry.configure(textvariable=self.computed)
        self.computed.set('—')
        summary=''
        try:
            m=self.motion()
            values=(abs(m.mm)/DISTANCE[self.distance_unit.get()],m.seconds/TIME[self.time_unit.get()],m.speed/SPEED[self.speed_unit.get()])
            self.computed.set(f'{values[inactive]:.8g}')
            summary=f'{m.mm:+.6g} mm   /   {m.seconds:.6g} s   /   {m.speed:.6g} mm/s'
            task=self.task()
            suffix=(f'峰速 {abs(task.peak):.6g} mm/s · 仅计算' if self.profile else
                    f'{task.hz} Hz · {task.target} 脉冲')
            self.hint.config(text=summary+'    ·    '+suffix,fg='#076a61')
        except (ValueError,OverflowError) as exc:
            self.hint.config(text=(summary+'   ·   ' if summary else '')+str(exc),fg='#a6301c')
