"""Classic desktop for PLC checks, control, monitoring and motion calculations."""
import json
import zipfile
import shutil
from tkinter import filedialog
from rail_studio.dashboard import Dashboard
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from statistics import median
from pathlib import Path
from dataclasses import asdict,replace
from queue import SimpleQueue, Queue, Full
from threading import Thread,Event
import tkinter as tk
from tkinter import ttk,messagebox
from rail_studio.experiment import record, live, enrich
from rail_studio.settings_panel import Settings
from rail_studio.original_control import Session,Task,connect,PERIOD,ZONE_KEYS,zone_inputs
from rail_studio.curve_trace import CurveTrace
from rail_studio.calibration import Store, NOMINAL, write_json
from rail_studio.plc_link import LinkError, SlowRead
from rail_studio.limits import MAX_SEGMENT_MM, MAX_MM_S

ROOT=Path(__file__).resolve().parents[1]/'runs'
MODES={'现场只读预检':'check','现场单段运动':'control','离线梯形规划':'profile','现场实时监测':'monitor'}


@contextmanager
def single_writer(root):
    import msvcrt
    root.mkdir(parents=True,exist_ok=True)
    with (root/'controller.lock').open('a+b') as lock:
        lock.seek(0)
        try:msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
        except OSError as exc:raise RuntimeError("本机已有控制或读取任务，请先结束其他现场任务。") from exc
        try:yield
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(),msvcrt.LK_UNLCK,1)


def trial(mode,task,stop,notify,root=ROOT,*,joint=None,checked_at=None):
    if mode=='monitor':
        folders=[]
        def stream():
            with single_writer(root):
                for r in live(3600,PERIOD,stop):
                    r['phase']='只读监测'
                    yield r
        try:
            folder=record(stream(),mode,task.k,PERIOD,'现场只读 · 最长 60 分钟 · 电脑接收时间',
                          root,on_sample=notify,on_folder=folders.append)
            return folder,dict(mode=mode,error='')
        except Exception as exc:
            return folders[0] if folders else None,dict(mode=mode,error='监测中断：'+str(exc),
                                                        link_error=exc.kind if isinstance(exc,LinkError) else '')
    if mode not in ('control','check'):
        raise ValueError(mode)
    with single_writer(root):
        if mode=='check':
            return _check(task,stop,notify,root)
        if joint is not None:
            joint.prepare(stop,notify,checked_at)
            return _control(task,stop,notify,root,joint=joint)
        return _control(task,stop,notify,root)


def _check(task,stop,notify,root):
    """Only a user-initiated read-only check may reconnect. Never replay a command."""
    failures=[]
    baseline=None
    rows=[]
    checked_at=None
    error=link_error=''
    for attempt in range(4):
        if stop.is_set():
            error="已取消预检"
            break
        device=None
        rows=[]
        retry=False
        try:
            device=connect()
            session=Session(device,task,stop)
            rows=session.rows
            session.preflight(manual=True)
            checked_at=time.monotonic()
            error=link_error=''
        except Exception as exc:
            error=str(exc) or type(exc).__name__
            link_error=exc.kind if isinstance(exc,LinkError) else ''
            retry=isinstance(exc,SlowRead) or link_error in ('连接超时','读取超时','读取中断')
        finally:
            if device is not None:device.s.close()
        for row in rows:
            state=tuple(row[k] for k in ('D100','M500','D502','D504','D510','D512'))
            if baseline is None:baseline=state
            if state!=baseline:
                error='预检期间位置、方向或分区参数变化。'+error
                retry=False
                break
        if not error or not retry or attempt==3:
            break
        failures.append(dict(error=error,rows=list(rows)))
        if stop.wait(.4*(attempt+1)):
            error="已取消预检"
            break
    for row in rows:notify(row.copy())
    if error:notify({'issue':error})
    info=f'只读预检 · 重试 {len(failures)} 次 · '+(error or '通过')
    folder=record(iter(rows),'check',task.k,PERIOD,info,root)
    detail=dict(mode='check',task=asdict(task),original={},commands=[],stop_confirmed=False,
                error=error,link_error=link_error,result={},retries=failures)
    (folder/'trial.json').write_text(json.dumps(detail,ensure_ascii=False,indent=2),encoding='utf8')
    if not error and checked_at is not None:
        detail['checked_at']=checked_at
        detail['checked_inputs']=zone_inputs(rows[-1])
        detail['checked_zones']=tuple(rows[-1][key] for key in ZONE_KEYS)
        detail['checked_position']=rows[-1]['D100']
    return folder,detail


class RingLog:
    """Stream long runs to disk without blocking the PLC thread on file I/O."""
    def __init__(self,task,stop,notify,root,info):
        self.stop,self.notify=stop,notify
        self.samples=Queue(maxsize=4096)
        self.ready=Event()
        self.error=None
        self.folder=None
        self.summary=info
        self.stop_s=None
        self.observation=None
        trace=CurveTrace(task) if task.two_speed and task.hz>task.curve_hz else None
        def stream():
            self.ready.set()
            while True:
                item=self.samples.get()
                if item is None:
                    if trace:
                        self.observation=trace.result(self.stop_s)
                        if self.observation:
                            self.summary+=f' · 本机发送 M12 于 {self.stop_s:.4f} s · '+self.observation['summary']
                    return
                if trace:trace.observe(item)
                yield item
        def writer():
            try:
                self.folder=record(stream(),'control',task.k,PERIOD,info,root,plot_limit=6000,summary=lambda:self.summary)
            except Exception as exc:
                self.error=exc
                self.stop.set()
            finally:
                self.ready.set()
        self.worker=Thread(target=writer,daemon=False)
        self.worker.start()
        self.ready.wait()
        if self.error:raise self.error

    def push(self,row):
        self.notify(row.copy())
        if self.error:return
        try:
            self.samples.put_nowait(row)
        except Full:
            self.error=RuntimeError("采样写入积压，记录不完整")
            self.stop.set()

    def finish(self,commands):
        # A retry after an unacknowledged stop cannot establish the original timing.
        for stamp,key,value,status in commands:
            if key=='M12' and value==1:
                if status=='已应答':self.stop_s=stamp
                break
        while self.worker.is_alive():
            try:
                self.samples.put(None,timeout=.1)
                break
            except Full:continue
        self.worker.join()
        return self.folder


def speed_summary(result):
    text=(f"D506 指令峰值 {result['command_mm_s']:+.2f} mm/s · "
          f"D1200 绝对峰值 {result['peak_d1200_mm_s']:.2f} mm/s（计算值）")
    if 'straight_setpoint_mm_s' in result:
        name='直线' if 'curve_setpoint_mm_s' in result else '弯后'
        text=f"{name}设定 {result['straight_setpoint_mm_s']:+.2f} mm/s · "+text
        if name=='直线':
            text+=f" · 弯道 {result['curve_setpoint_mm_s']:.2f} mm/s"
        if not result['setpoint_seen']:
            note=f"未采到{name}目标指令"
            if not result['exit_seen']:
                note+=f"，未采到出弯信号 {result['exit_input']}"
            text=note+"\n"+text
    return text


def start_timing(rows,commands,sign):
    sent=next((t for t,key,value,state in commands
               if ((key=='M11' and value==1) or key=='D1528') and state=='已应答'),None)
    if sent is None or not rows:
        return None
    before=rows[0]
    origin=datetime.fromisoformat(before['pc_time'])-timedelta(seconds=before['t_s'])

    def local(t):
        return (origin+timedelta(seconds=t)).isoformat(timespec='milliseconds')

    timing=dict(command_pc_time=local(sent),first_pulse_sample_pc_time=None,
                estimated_pulse_start_pc_time=None)
    estimates=[]
    hz=None
    for r in rows[1:]:
        count=r['D100']*sign
        if not (r['M21'] and r['D202']==10) or count<=0 or r['D100']==before['D100']:
            if estimates:break
            continue
        if hz is None:
            timing['first_pulse_sample_pc_time']=r['pc_time']
            first_reply=r['t_s']
            hz=r['D506']*sign
        if hz<=0 or r['D506']*sign!=hz:break
        # Approximate the PLC read instant by the D100 request/reply midpoint.
        estimates.append((r['position_request_s']+r['t_s'])/2-count/hz)
        if len(estimates)==3:break
    if len(estimates)>=2 and max(estimates)-min(estimates)<=.005:
        start=median(estimates)
        if sent<=start<=first_reply:
            timing['estimated_pulse_start_pc_time']=local(start)
    return timing


def _control(task,stop,notify,root,*,joint=None):
    device=connect()
    backup=None
    def save(old):
        nonlocal backup
        name=datetime.now().strftime('before_%Y%m%d_%H%M%S_%f.json')
        payload=dict(original=old,task=asdict(task))
        if task.map_zones:
            payload['mapped_hz']=list(task.running_zones)
        write_json(root/name,payload)
        if json.loads((root/name).read_text(encoding="utf8"))!=json.loads(json.dumps(payload)):
            raise RuntimeError("写前备份核对失败")
        backup=name
    info=f'目标 {task.mm:g} mm / {task.seconds:g} s · {task.k:g} pulse/mm · 提前 {task.lead:g} s'
    if task.ring:
        target=f'按距离 {abs(task.mm):g} mm' if task.stop_by=='distance' else f'按时间 {task.seconds:g} s'
        if task.map_zones:
            info=f'原厂双速 · {target}停车 · 直线 {task.hz} Hz · 弯道 {task.curve_hz} Hz · 原四区 {task.zones} Hz'
        elif task.uses_selector:
            info=(f'PLC 起点选档 · {target}停车 · 直线 {task.hz} Hz · 弯道 {task.curve_hz} Hz'
                  f' · 起步{"直线" if task.start_gear==2 else "弯道"}档')
        else:
            info=f"环形 · {target}停车 · 弯后设定 {task.sign*task.hz} Hz · 原分区 {task.zones} Hz · 本次分区 {task.running_zones if task.zones else '未确认'} Hz"
    log=None
    session=Session(device,task,stop,notify,save)
    error=link_error=''
    try:
        if task.ring:
            log=RingLog(task,stop,notify,root,info)
            session.notify=log.push
        if joint is None:
            session.run()
        else:
            session.run(before_start=lambda: joint.before_start(stop))
    except Exception as exc:
        error=str(exc) or type(exc).__name__
        if isinstance(exc,LinkError):link_error=exc.kind
        if task.map_zones:
            if exc.__context__ is not None and not exc.__cause__:
                error=f"{exc.__context__}。{error}"
            if session.mapping_restored:
                error+='。已回读确认四区与方向恢复。'
            elif session.changed or session.mapping_uncertain:
                error+=f'。未确认恢复，请保持停机，核对 D502、D504、D510、D512、M500 和 {backup}。'
        elif task.uses_selector and (session.changed or session.selector.armed):
            error+='。请确认现场停机，核对双速任务和方向，不自动重发。'
        elif task.project_run and session.changed:
            error+='。先确认停机，核对 '+('D504/M500' if task.ring else 'D502/M500')+' 是否已恢复，勿直接重启。'
        notify({'issue':error})
    finally:
        try:
            device.s.close()
            if log and log.error:error+=f' 记录不完整 · {log.error}'
            if error:info+=' · 中断 '+error
            if session.result:
                info+=f" · 末次估算 {session.result['position_mm']:.2f} mm · 脉冲窗口 {session.result['pulse_window_s']:.3f} s"
                info+=" · "+speed_summary(session.result)
        finally:
            if log:
                log.summary=info
                folder=log.finish(session.log)
                if not folder:error+=f' 记录保存失败 · {log.error}'
    if not log:folder=record(iter(session.rows),'control',task.k,PERIOD,info,root)
    detail=dict(mode='control',task=asdict(task),original=session.old,commands=session.log,
                stop_confirmed=session.stopped,error=error,link_error=link_error,result=session.result)
    if task.ring:
        detail['d504_restored']=session.d504_restored
    if task.map_zones:
        detail.update(backup=backup, mapping_verified=session.mapping_verified,
                      mapping_restored=session.mapping_restored,mapped_hz=task.running_zones if task.zones else None)
    if task.uses_selector:
        detail.update(backup=backup,requested_gear=task.start_gear,protocol="RailStart v2")
    if log and log.observation:
        detail['curve_trace']=log.observation
    detail['start_timing']=start_timing(session.start_rows,session.log,task.sign)
    if joint is not None:
        detail.update(backup=backup, joint_session=joint.box.name, joint_request=joint.request_id)
    if folder:(folder/'trial.json').write_text(json.dumps(detail,ensure_ascii=False,indent=2),encoding='utf8')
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
        self.checked_inputs=()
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
        tk.Label(controls,text=f'单段 ≤ {MAX_SEGMENT_MM:,} mm  ·  速度 ≤ {MAX_MM_S/1000:g} m/s  ·  需设备侧独立限速与停车',bg='white',fg='#98401b').grid(row=0,column=0,sticky='w')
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
        mode=MODES[self.mode.get()]
        self.form.frame.pack_forget()
        self.monitor_config.pack_forget()
        chosen=self.monitor_config if mode=='monitor' else self.form.frame
        chosen.pack(before=self.controls,fill='x',padx=16,pady=(8,0))
        self.halt.config(text='停止记录' if mode=='monitor' else '请求停止')
        self.form.profile=mode=='profile'
        self.form.refresh()
        note,action={
            'check':('只读预检 · 192.168.1.5 站号 1 · 不写任何寄存器','检查现场'),
            'control':('实机运动 · 必须有人值守 · 断线可能持续运动 · 软件停止不能代替现场急停','确认运动…'),
            'profile':('离线梯形规划 · 速度输入为平均值，另检查峰速 · 不连接 PLC','计算参数'),
            'monitor':('只读监测 · 192.168.1.5 · 停止记录不会停止电机','开始监测'),
        }[mode]
        self.note.config(text=note)
        self.go.config(text=action)
        self.msg.config(text='灰色数值自动计算。手填系数仅本次有效，校准向导和历史记录请使用 Qt 版。')
        if mode=='monitor':self.msg.config(text='适用于触摸屏操作时观察。位置和路程为脉冲估算。')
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
        if mode=='profile':
            self.msg.config(text=task.summary(),fg='#124659')
            return
        if mode=='control':
            if self.active.warning:
                messagebox.showwarning('请确认校准配置',self.active.warning);return
            if self.checked is None or time.monotonic()-self.checked>120:
                messagebox.showwarning('需要预检','请先完成现场只读预检，在两分钟内发起单次运动。')
                return
            task=replace(task,start_inputs=self.checked_inputs)
            text=(f'192.168.1.5  /  站号 1\n目标 {task.mm:+g} mm，{task.seconds:g} 秒，{task.hz} pulse/s，{task.hz/task.k:.3f} mm/s。\n'
                  f'系数 {task.k:.6f} pulse/mm。会临时写入 D502、M500 并触发 M11/M12。\n'
                  f'{task.input_notice()}{task.confirmation()}'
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
        if MODES[self.mode.get()]=='monitor':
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
                elif info['mode']=='check':
                    self.checked=info['checked_at']
                    self.checked_inputs=info['checked_inputs']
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

