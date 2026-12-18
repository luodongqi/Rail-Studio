"""Live display of the same enriched rows used for export."""
from collections import deque
import tkinter as tk
from tkinter import ttk

TEAL='#00776f'
BLUE='#3857aa'
ORANGE='#c56014'
INK='#16334a'


class Dashboard:
    def __init__(self,root):
        self.rows=deque(maxlen=1500)
        self.frame=tk.Frame(root,bg='#edf2f6')
        self.frame.pack(fill='both',expand=True,padx=16)
        self.values=[]
        cards=tk.Frame(self.frame,bg='#edf2f6')
        cards.pack(fill='x')
        for i,(label,col) in enumerate([('累计路程  mm',TEAL),('本段位移  mm',INK),
                ('轴位置  mm',INK),('D1200  mm/s',TEAL),('自动指令  mm/s',ORANGE)]):
            b=tk.Frame(cards,bg='white',padx=6,pady=3)
            b.grid(row=0,column=i,sticky='ew',padx=(0,4 if i<4 else 0))
            cards.columnconfigure(i,weight=1,uniform='v')
            tk.Label(b,text=label,bg='white',fg='#526879',anchor='w').pack(fill='x')
            value=tk.Label(b,text='—',bg='white',fg=col,font=('Consolas',15,'bold'),anchor='w')
            value.pack(fill='x')
            self.values.append(value)
        bar=tk.Frame(self.frame,bg='#edf2f6')
        bar.pack(fill='x',pady=3)
        self.span=ttk.Combobox(bar,values=('10 s','30 s','60 s'),width=6,state='readonly')
        self.span.current(1)
        self.span.pack(side='right')
        self.which=ttk.Combobox(bar,values=('累计路程','本段位移','轴位置'),width=10,state='readonly')
        self.which.current(0)
        self.which.pack(side='right',padx=6)
        for opt in (self.which,self.span):opt.bind('<<ComboboxSelected>>',self.draw)
        self.stamp=tk.Label(bar,bg='#edf2f6',fg=INK,anchor='w')
        self.stamp.pack(side='left',fill='x',expand=True)
        self.sensors=tk.Label(self.frame,bg='#edf2f6',fg=INK,anchor='w')
        self.sensors.pack(side='bottom',fill='x',pady=(3,0))
        self.canvas=tk.Canvas(self.frame,bg='white',highlightthickness=0)
        self.canvas.pack(fill='both',expand=True)
        self.canvas.bind('<Configure>',self.draw)
        self.reset()

    def reset(self):
        self.rows.clear()
        for v in self.values:v.configure(text='—')
        self.stamp.config(text='等待采样   ·   路程与位置均为脉冲估算')
        self.sensors.config(text='X0–X6   等待采样')
        self.draw()

    def display(self):
        if not self.rows:return
        r=self.rows[-1]
        for v,key in zip(self.values,('path_mm','segment_mm','position_mm','D1200','auto_cmd')):
            v.configure(text='—' if r[key] is None else f'{r[key]:,.2f}')
        stamp=r['pc_time'].replace('T',' ') if r['pc_time']!='SIM' else '模拟时钟'
        self.stamp.config(text=f"{r.get('phase','监测')}  ·  {stamp}   |   {r['t_s']:.3f} s    #{r['sample_id']}    {r['read_ms']:.1f} ms/轮")
        bits='  '.join(f"X{i}={r[f'X{i}']}" for i in range(7))
        other=f"   D502 {r['D502']}   反转 {r['M500']}   轴忙 {r['SM460']}" if 'D502' in r else ''
        self.sensors.config(text=f"{bits}   M21 {r['M21']}   D100 {r['D100']}   段 {r['segment']+1}"+other,
                            fg='#a23320' if r['X2'] or r['X1'] else INK)
        self.draw()

    def draw(self,*_):
        c=self.canvas
        w,h=c.winfo_width(),c.winfo_height()/2
        if w<200 or h<60:return
        c.delete('all')
        index=self.which.current()
        key=('path_mm','segment_mm','position_mm')[index]
        series=[[(key,TEAL)], [('pulse_speed',BLUE),('D1200',TEAL),('auto_cmd',ORANGE)]]
        end=self.rows[-1]['t_s'] if self.rows else 0
        left=max(0,end-int(self.span.get().split()[0]))
        rows=[r for r in self.rows if r['t_s']>=left]
        x=lambda t:78+(w-105)*(t-left)/max(1,end-left)
        for j,curves in enumerate(series):
            top=j*h+29
            bottom=(j+1)*h-23
            c.create_text(15,j*h+14,text=(self.which.get()+'  /  mm' if not j else '速度  /  mm/s'),
                          anchor='w',fill=INK,font=('Microsoft YaHei',9,'bold'))
            if j:
                for i,(name,col) in enumerate([('脉冲差分',BLUE),('D1200',TEAL),('自动指令',ORANGE)]):
                    c.create_text(w-285+92*i,j*h+14,text='● '+name,fill=col,anchor='w')
            vals=[r[k] for r in rows for k,_ in curves if r[k] is not None]
            lo=min([0]+vals)
            hi=max([0]+vals)
            if hi==lo:hi+=1
            y=lambda v:bottom-(bottom-top)*(v-lo)/(hi-lo)
            n=4 if h>165 else 2
            for i in range(n+1):
                v=lo+i*(hi-lo)/n
                c.create_line(78,y(v),w-27,y(v),fill='#d9e4ed')
                c.create_text(70,y(v),text=f'{v:.5g}',fill='#475e73',anchor='e')
            for i in range(6):
                t=left+max(1,end-left)*i/5
                c.create_line(x(t),top,x(t),bottom,fill='#edf2f6')
                c.create_text(x(t),bottom+12,text=f'{t:.1f}s',fill='#536c82')
            for r in rows:
                if r['boundary']:
                    c.create_line(x(r['t_s']),top,x(r['t_s']),bottom,fill='#ac7687',dash=(3,3))
            for k,col in curves:
                pts=[]
                def flush():
                    if len(pts)>=4:c.create_line(*pts,fill=col,width=2)
                    if pts:
                        xx,yy=pts[-2:]
                        c.create_oval(xx-2,yy-2,xx+2,yy+2,outline=col,fill=col)
                    pts.clear()
                for r in rows:
                    if r[k] is None or r['boundary']:flush()
                    if r[k] is not None:pts.extend((x(r['t_s']),y(r[k])))
                flush()
