"""Desktop entry. Running without arguments always defaults to simulation."""
import json
import zipfile
import shutil
from tkinter import filedialog
from rail_studio.dashboard import Dashboard
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from dataclasses import asdict
from queue import SimpleQueue
from threading import Thread,Event
import tkinter as tk
from tkinter import ttk,messagebox
from rail_studio.experiment import record, demo, live, enrich
from rail_studio.settings_panel import Settings
from rail_studio.original_control import Session,Task,connect,PERIOD
from rail_studio.es3_sim import Simulator
from rail_studio.calibration import Store, NOMINAL

ROOT=Path(__file__).resolve().parents[1]/'runs'
MODES={'离线模拟':'simulation','现场只读预检':'check','现场单段运动':'control','离线梯形规划':'profile','现场实时监测':'monitor'}


@contextmanager
def single_writer(root):
    import msvcrt
    root.mkdir(parents=True,exist_ok=True)
    with (root/'controller.lock').open('a+b') as lock:
        lock.seek(0)
        try:msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
        except OSError as exc:raise RuntimeError("本机已有控制任务") from exc
        try:yield
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(),msvcrt.LK_UNLCK,1)


def trial(mode,task,stop,notify,root=ROOT,pace=1):
    if mode=='monitor':
        folders=[]
        def stream():
            for r in live(3600,PERIOD,stop):
                r['phase']='只读监测'
                yield r
        try:
            folder=record(stream(),mode,task.k,PERIOD,'现场只读 · 最长 60 分钟 · 电脑接收时间',
                          root,on_sample=notify,on_folder=folders.append)
            return folder,dict(mode=mode,error='')
        except Exception as exc:
            return folders[0] if folders else None,dict(mode=mode,error='监测中断：'+str(exc))
    if mode=='profile':
        info=f'离线梯形规划 · {task.distance:.3f} mm / {task.duration:g} s · 峰速 {task.peak:.3f} mm/s · 合成反馈延迟 40 ms'
        def samples():
            for row in demo(task,PERIOD):
                if stop.is_set():raise RuntimeError("规划已取消")
                row.update(phase='规划',D502=0,M500=int(task.distance<0),SM460=row['M21'])
                notify(row.copy())
                yield row
        folder=record(samples(),'demo',task.k,PERIOD,info,root)
        return folder,dict(error='',mode=mode,summary=info)
    if mode=='control':
        with single_writer(root):
            return _trial(mode,task,stop,notify,root,pace)
    return _trial(mode,task,stop,notify,root,pace)


def _trial(mode,task,stop,notify,root,pace):
    if mode not in MODES.values():raise ValueError(mode)
    device=Simulator(rate=pace).plc() if mode=='simulation' else connect()
    def save(old):
        name=datetime.now().strftime('before_%Y%m%d_%H%M%S_%f.json')
        (root/name).write_text(json.dumps(dict(original=old,task=asdict(task))),encoding='utf8')
    session=Session(device,task,stop,notify,save if mode=='control' else None)
    info=f'目标 {task.mm:g} mm / {task.seconds:g} s · {task.k:g} pulse/mm · 提前 {task.lead:g} s'
    if mode=='check':info='预检仅查询，无写入'
    error=''
    try:
        if mode=='check':session.preflight()
        else:session.run()
    except Exception as exc:
        error=str(exc) or type(exc).__name__
        notify({'issue':error})
    finally:
        if mode!='simulation':device.s.close()
    if error:info+=' · 中断 '+error
    if session.result:
        info+=f" · 末次估算 {session.result['position_mm']:.2f} mm · 脉冲窗口 {session.result['pulse_window_s']:.3f} s"
    folder=record(iter(session.rows),mode,task.k,PERIOD,info,root)
    detail=dict(mode=mode,task=asdict(task),original=session.old,commands=session.log,
                stop_confirmed=session.stopped,error=error,result=session.result)
    (folder/'trial.json').write_text(json.dumps(detail,ensure_ascii=False,indent=2),encoding='utf8')
    return folder,detail


def export_files(folder,dest):
    dest=Path(dest)
    if dest.resolve().is_relative_to(folder.resolve()):
        raise ValueError("请另选位置，避免覆盖本次原始记录")
    if dest.suffix.lower()=='.csv':
        shutil.copyfile(folder/'samples.csv',dest)
    elif dest.suffix.lower()=='.zip':
        with zipfile.ZipFile(dest,'w',zipfile.ZIP_DEFLATED) as archive:
            for name in ('samples.csv','events.csv','meta.json','trial.json','index.html'):
                if (folder/name).is_file():archive.write(folder/name,name)
    else:
        raise ValueError("请选择 .csv 或 .zip 格式")


class Window:
    def __init__(self,root,store=None):
        self.root=root
        root.title('环形导轨实验台  /  实时监测版')
        root.geometry('1040x780')
        root.minsize(840,680)
        root.configure(bg='#edf2f6')
        self.q=SimpleQueue()
        self.running=False
        self.checked=None
        self.report=None
        self.stop=Event()
        self.folder=None
        h=tk.Frame(root,bg='#123247',padx=20,pady=12)
        h.pack(fill='x')
        tk.Label(h,text='环形导轨   /   单段运动实验',bg='#123247',fg='white',font=('Microsoft YaHei',16,'bold')).pack(side='left')
        self.mode=ttk.Combobox(h,state='readonly',width=18,values=list(MODES))
        self.mode.current(0)
        self.mode.pack(side='right')
        self.mode.bind('<<ComboboxSelected>>',self.change)
        self.note=tk.Label(root,bg='#fff0db',fg='#873e12',pady=7)
        self.note.pack(fill='x')
        self.store=store or Store()
        self.active=self.store.load()
        self.form=Settings(root,self.active.k)
        controls=self.controls=tk.Frame(root,bg='white',padx=14,pady=6)
        controls.pack(fill='x',padx=16,pady=(0,6))
        controls.columnconfigure(0,weight=1)
        tk.Label(controls,text='软件上限 3 m/s  ·  现场调试 ≤ 50 mm/s  ·  不具备独立安全限速',bg='white',fg='#98401b').grid(row=0,column=0,sticky='w')
        self.cal_status=tk.Label(controls,text=self.active.label,bg='white',fg='#285372')
        self.cal_status.grid(row=1,column=0,sticky='w')
        self.form.vars[3].trace_add('write',self.show_scale)
        self.show_scale()
        self.reset_k=ttk.Button(controls,text='恢复默认系数',command=self.reset_calibration)
        self.reset_k.grid(row=0,column=1,rowspan=2)
        self.go=ttk.Button(controls,command=self.start)
        self.go.grid(row=0,column=4,rowspan=2,padx=6,ipady=6)
        self.halt=tk.Button(controls,text='请求停止',command=self.cancel,bg='#ae3028',fg='white',relief='flat',padx=15,pady=8,state='disabled')
        self.halt.grid(row=0,column=5,rowspan=2)
        self.footer=tk.Frame(root,bg='#edf2f6')
        self.footer.pack(side='bottom',fill='x',padx=16,pady=12)
        self.open=ttk.Button(self.footer,text='打开本次报告',command=self.show_report,state='disabled')
        self.open.pack(side='right')
        self.msg=tk.Label(self.footer,text='',bg='#edf2f6',fg='#124659',wraplength=680,justify='left')
        self.msg.pack(side='left',fill='x',expand=True)
        self.export=ttk.Button(self.footer,text='导出 CSV / ZIP',command=self.export_data,state='disabled')
        self.export.pack(side='right',padx=6)
        self.msg.config(wraplength=560)
        self.panel=Dashboard(root)
        self.monitor_config=tk.Frame(root,bg='white',padx=14,pady=8)
        tk.Label(self.monitor_config,text='监测系数 pulse/mm',bg='white').pack(side='left')
        self.monitor_k=ttk.Entry(self.monitor_config,textvariable=self.form.vars[3],width=12)
        self.monitor_k.pack(side='left',padx=8)
        tk.Label(self.monitor_config,text='20 Hz 目标采样率   ·   自动保存 CSV   ·   最长 60 分钟   ·   仅记录，不发运动指令',bg='white',fg='#285372').pack(side='left')
        self.change()
        root.protocol('WM_DELETE_WINDOW',self.close)
        self.poll_id=root.after(40,self.poll)

    def change(self,*args):
        i=self.mode.current()
        self.form.frame.pack_forget()
        self.monitor_config.pack_forget()
        chosen=self.monitor_config if i==4 else self.form.frame
        chosen.pack(before=self.controls,fill='x',padx=16,pady=(8,0))
        self.halt.config(text='停止记录' if i==4 else '请求停止')
        self.form.profile=i==3
        self.form.refresh()
        self.note.config(text=['离线模拟 · 不连接设备 · 使用现场调试范围','只读预检 · 192.168.1.5 站号 1 · 不写任何寄存器','实机运动 · 必须有人值守 · 断线可能持续运行 · 软件停止不能代替现场急停','离线梯形规划 · 速度输入为平均值，另检查峰速 · 不连接 PLC','只读监测 · 192.168.1.5 · 停止记录不会停止电机'][i])
        self.go.config(text=['运行模拟','检查现场','确认运动…','生成曲线','开始监测'][i])
        self.msg.config(text='灰色数值自动计算。手填系数仅本次有效，校准向导和历史记录请使用 Qt 版。')
        if i==4:self.msg.config(text='适用于触摸屏操作时观察。位置和路程为脉冲估算。')
        self.reset_view()

    def reset_view(self):
        self.panel.reset()
        self.report=self.folder=None
        self.export.config(state='disabled')
        self.open.config(state='disabled')

    def show_scale(self,*_):
        try:temporary=float(self.form.vars[3].get())!=self.active.k
        except ValueError:temporary=True
        text=self.active.warning or ('手动输入 · 仅本次有效' if temporary else self.active.label)
        self.cal_status.config(text=text,fg='#ae3028' if self.active.warning else '#285372')

    def reset_calibration(self):
        if self.running or not messagebox.askyesno('恢复默认系数',
                f'恢复为 {NOMINAL} pulse/mm 并用于下次启动？校准历史会保留。',default='no'):return
        try:self.active=self.store.activate()
        except OSError as exc:
            messagebox.showerror('保存失败',str(exc));return
        self.checked=None
        self.form.vars[3].set(str(self.active.k))
        self.reset_view()

    def start(self):
        if self.running:return
        mode=MODES[self.mode.get()]
        try:
            if mode=='monitor':
                task=Task(100,5,float(self.form.vars[3].get()))
            else:
                task=self.form.task() if mode!='check' else Task(100,5,self.active.k)
        except (ValueError,OverflowError) as exc:
            messagebox.showerror('参数无效',str(exc));return
        if mode=='control':
            if self.active.warning:
                messagebox.showwarning('请确认校准配置',self.active.warning);return
            if self.checked is None or time.monotonic()-self.checked>120:
                messagebox.showwarning('需要预检','请先完成现场只读预检，在两分钟内发起单次运动。')
                return
            text=(f'192.168.1.5  /  站号 1\n目标 {task.mm:+g} mm，{task.seconds:g} 秒，{task.hz} pulse/s，{task.hz/task.k:.3f} mm/s。\n'
                  f'系数 {task.k:.6f} pulse/mm。会临时写入 D502、M500 并触发 M11/M12。\n'
                  '确认已核实设备身份、速度和行程范围，现场有人可独立停车，触摸屏无人同时操作。\n'
                  '断线可能持续运动。确认执行本次实机任务？')
            if not messagebox.askyesno('实机运动确认',text,default='no'):return
            if time.monotonic()-self.checked>120:
                messagebox.showwarning('需要预检','预检已过期，请重新检查。');return
        self.checked=None
        self.msg.config(fg='#124659')
        self.running=True
        self.reset_view()
        self.k=task.k
        self.stop.clear()
        self.mode.config(state='disabled')
        self.reset_k.config(state='disabled')
        self.monitor_k.config(state='disabled')
        self.form.locked=True
        self.form.refresh()
        for e in [self.go,self.open]:e.config(state='disabled')
        self.halt.config(state='normal' if mode!='check' else 'disabled')
        self.msg.config(text='连接只读监测…' if mode=='monitor' else '正在准备…')
        def run():
            try:
                self.q.put(trial(mode,task,self.stop,self.q.put))
            except Exception as exc:
                self.q.put((None,dict(error='连接或保存失败，请核实现场状态。'+str(exc))))
        Thread(target=run,daemon=False).start()

    def cancel(self):
        self.stop.set()
        if self.mode.current()==4:
            self.msg.config(text='正在保存记录，不向电机发出停止指令。')
            return
        self.msg.config(text='已请求停止，等待确认。若实机未停请立即现场处置。')

    def poll(self):
        dirty=False
        while not self.q.empty():
            item=self.q.get()
            if isinstance(item,tuple):
                folder,info=item
                self.running=False
                self.mode.config(state='readonly')
                self.reset_k.config(state='normal')
                self.monitor_k.config(state='normal')
                self.form.locked=False
                self.form.refresh()
                self.go.config(state='normal')
                self.halt.config(state='disabled')
                if folder and (folder/'samples.csv').is_file() and (folder/'samples.csv').stat().st_size:
                    self.folder=folder
                    self.export.config(state='normal')
                if folder and (folder/'index.html').exists():
                    self.report=folder/'index.html'
                    self.open.config(state='normal')
                if info['error']:
                    text=info['error']
                    self.msg.config(fg='#ae3028')
                    if info.get('commands') and not info.get('stop_confirmed'):text+='  请现场确认停机及参数。'
                elif info['mode']=='monitor':
                    text='只读监测结束 · 已自动保存，可导出带时间戳的 CSV 或整套 ZIP' if self.folder else '未收到采样数据'
                elif info['mode']=='profile':
                    text=info['summary']
                elif info['mode']=='check':
                    self.checked=time.monotonic()
                    text='只读预检通过。未测试写入或停车能力。'
                else:
                    v=info['result']
                    text=f"已确认静止 · 估算位移 {v['position_mm']:.2f} mm · 脉冲窗口 {v['pulse_window_s']:.3f} s · 估算偏差 {v['error_mm']:+.2f} mm / {v['time_error_s']:+.3f} s"
                self.msg.config(text=text)
            elif 'issue' in item:
                self.msg.config(text=item['issue'],fg='#ae3028')
            else:
                previous=self.panel.rows[-1] if self.panel.rows else None
                if 'sample_id' not in item:
                    enrich(item,previous,self.k,PERIOD)
                self.panel.rows.append(item)
                dirty=True
        if dirty:
            self.panel.display()
            if self.running and not self.stop.is_set():
                self.msg.config(text='正在采样 · 虚线为分段边界 · 路程按连续脉冲差值估算')
        self.poll_id=self.root.after(40,self.poll)

    def export_data(self):
        if self.running or not self.folder:return
        dest=filedialog.asksaveasfilename(title='导出带时间戳的数据',defaultextension='.csv',
            initialfile=self.folder.name,filetypes=[('采样表 CSV','*.csv'),('全部文件 ZIP','*.zip')])
        if not dest:return
        try:
            export_files(self.folder,Path(dest))
            self.msg.config(text='已导出 '+str(dest))
        except (OSError,ValueError) as exc:
            messagebox.showerror('无法导出',str(exc))

    def close(self):
        if self.running:self.cancel()
        else:self.root.destroy()

    def show_report(self):
        import webbrowser
        webbrowser.open(self.report.as_uri())


if __name__=='__main__':
    root=tk.Tk()
    Window(root)
    root.mainloop()

