"""Qt desktop frontend. Uses the existing task validator, session and recorder."""
import sys
import time
import webbrowser
from collections import deque
from datetime import datetime
from pathlib import Path
from queue import SimpleQueue
from threading import Event,Thread
from PySide6.QtCore import Qt,QTimer,QRectF,QPointF,QSize
from PySide6.QtGui import QColor,QFont,QPainter,QPainterPath,QPen,QLinearGradient,QPixmap,QIcon
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (QApplication,QWidget,QLabel,QFrame,QPushButton,QVBoxLayout,
    QHBoxLayout,QComboBox,QLineEdit,QMessageBox,QFileDialog,QButtonGroup,QScrollArea,QSizePolicy)
from rail_studio.console_rail import trial,export_files,MODES
from rail_studio.original_control import Task,PERIOD
from rail_studio.experiment import Move,demo,enrich,SENSORS
from rail_studio.limits import PAIRS,DISTANCE,SPEED,solve
from rail_studio.calibration import Store, NOMINAL, check_k
from rail_studio.calibration_ui import CalibrationDialog, HistoryDialog, confirm

NAVY='#14253c'
BLUE='#2764e7'
TEAL='#009984'
AMBER='#d88023'
MUTED='#657790'
ALIGN=Qt.AlignmentFlag
ICONS={
'logo':'<rect x="2" y="4" width="20" height="16" rx="8"/><rect x="6" y="8" width="12" height="8" rx="4"/><circle cx="15" cy="4" r="2.5" fill="#64edd7" stroke="none"/>',
'tune':'<path d="M3 6h5m4 0h9M3 18h10m4 0h4M3 12h12m4 0h2"/><circle cx="10" cy="6" r="2"/><circle cx="15" cy="18" r="2"/><circle cx="17" cy="12" r="2"/>',
'arrow':'<path d="M3 12h18m-6-6 6 6-6 6"/>',
'path':'<circle cx="5" cy="18" r="2"/><circle cx="19" cy="6" r="2"/><path d="M7 18h10a3 3 0 0 0 0-6H7a3 3 0 0 1 0-6h10"/>',
'axis':'<path d="M2 12h20M6 8v8m12-8v8M12 4v16"/>',
'target':'<circle cx="12" cy="12" r="8"/><circle cx="12" cy="12" r="3"/><path d="M12 1v4m0 14v4M1 12h4m14 0h4"/>',
'speed':'<path d="M3 18a10 10 0 1 1 18 0M12 14l5-6"/><circle cx="12" cy="14" r="2"/>',
'pulse':'<path d="M2 12h5l3-9 4 18 3-9h5"/>',
'chart':'<path d="M3 3v18h18M6 15l5-6 4 3 6-8"/>',
'play':'<path d="M6 4l14 8-14 8Z" fill="white"/>',
'stop':'<rect x="5" y="5" width="14" height="14" rx="2"/>',
'save':'<path d="M12 3v12m-5-5 5 5 5-5M3 15v5h18v-5"/>',
'file':'<path d="M5 2h9l5 5v15H5ZM14 2v6h5M9 12h6m-6 4h6"/>',
'chip':'<rect x="5" y="5" width="14" height="14" rx="3"/><path d="M9 2v3m6-3v3M9 19v3m6-3v3M2 9h3m-3 6h3m14-6h3m-3 6h3"/>',
}
def icon(name,color=BLUE,size=18):
    svg=f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" stroke="{color}" fill="none" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">{ICONS[name]}</svg>'
    px=QPixmap(size*2,size*2);px.fill(Qt.transparent)
    p=QPainter(px);QSvgRenderer(svg.encode()).render(p);p.end();px.setDevicePixelRatio(2)
    return QIcon(px)

def box(parent=None,vertical=False,margin=0,gap=8):
    l=(QVBoxLayout if vertical else QHBoxLayout)(parent)
    l.setContentsMargins(margin,margin,margin,margin);l.setSpacing(gap)
    return l

def label(text='',kind=''):
    w=QLabel(text);w.setObjectName(kind);w.setTextFormat(Qt.PlainText)
    return w

def badge(name,color=BLUE,size=18):
    w=label();w.setPixmap(icon(name,color,size).pixmap(QSize(size,size)));return w

def card(layout,vertical=True,margin=15,gap=8,stretch=0):
    w=QFrame();w.setObjectName('card');layout.addWidget(w,stretch)
    return box(w,vertical,margin,gap)

def button(text,fn,kind='',symbol=None,color=NAVY):
    b=QPushButton(text);b.setObjectName(kind);b.clicked.connect(fn);b.setCursor(Qt.PointingHandCursor)
    if symbol:b.setIcon(icon(symbol,color))
    return b

def combo(items):
    w=QComboBox();w.addItems(list(items));w.setCursor(Qt.PointingHandCursor);return w

STYLE="""
QWidget {font-family:'Microsoft YaHei UI';font-size:13px;color:#203550}
#window,#surface {background:#eef3f9}
#top {background:#102339}
#card {background:white;border:1px solid #dbe4ef;border-radius:13px}
QLabel {background:transparent;border:none}
#name {font-size:19px;font-weight:700;color:white}
#sub {color:#a4b8d0;font:12px 'Consolas'}
#title {font-size:15px;font-weight:700;color:#132945}
#muted {font-size:12px;color:#657790}
#reading {font: bold 26px 'Consolas';color:#142941}
#unit {font-size:11px;color:#647994}
#pill {background:#173f4a;color:#8cead6;border-radius:11px;padding:5px 12px}
#info {background:#edf5ff;color:#2657ad;border-radius:8px;padding:9px;font-size:12px}
#status {color:#364c67;font-size:12px}
QLineEdit,QComboBox,QPushButton {border:1px solid #d6e0eb;border-radius:7px;background:white;padding:6px 10px;min-height:19px}
QLineEdit {font:15px 'Consolas';background:#fbfcfe}
QLineEdit:focus,QComboBox:focus {border:1px solid #306eea}
QPushButton:hover,QComboBox:hover {background:#eff5ff;border-color:#98b5eb}
QPushButton:pressed {background:#dce9ff}
QPushButton:checked {background:#eaf2ff;color:#1f5fdb;border-color:#86affd;font-weight:600}
QPushButton:disabled,QComboBox:disabled,QLineEdit:disabled {background:#f4f7fa;color:#8394a9;border-color:#e2e8f0}
QLineEdit:read-only {background:#eff6ff;color:#245bb0;border-color:#cee0fe}
#primary {background:#245fe1;color:white;border:none;font-weight:bold;padding:10px}
#primary:hover {background:#164fc6}
#primary:disabled {background:#a6bbda}
#stop {color:#c02635;background:#fff4f3;border:1px solid #f5c9cc;padding:9px}
#stop:disabled {color:#91a0b4;background:#f3f6fa;border-color:#dae4ef}
#nav {background:transparent;color:#bfcfe2;border:none;font-weight:500;padding:8px 13px}
#nav:hover {background:#203a56;color:white}
#nav:checked {background:#30598a;color:white}
#nav:disabled:!checked {color:#7489a1}
#nav[real="true"]:checked {background:#983837}
#small {font-size:12px;padding:3px 10px;min-height:18px}
QScrollArea {border:none;background:transparent}
QToolTip {background:#162a41;color:white;padding:4px}
"""

class Chart(QWidget):
    def __init__(self,owner,speed=False):
        super().__init__()
        self.host=owner;self.speed=speed
        self.setMinimumHeight(105)
        self.setMouseTracking(True)
        self.setCursor(Qt.CrossCursor)
        self.setSizePolicy(QSizePolicy.Expanding,QSizePolicy.Expanding)

    def mouseMoveEvent(self,e):
        self.host.cursor=max(0,min(1,(e.position().x()-62)/max(1,self.width()-83)))
        self.host.redraw()

    def leaveEvent(self,e):
        self.host.cursor=None;self.host.redraw()

    def paintEvent(self,e):
        s=self.host
        p=QPainter(self);p.setRenderHint(QPainter.Antialiasing)
        p.setFont(QFont('Consolas',9))
        l,r,t,b=62,self.width()-21,10,self.height()-24
        data=s.visible
        start,end=s.bounds
        keys=[('pulse_speed','#8d9bb2'),('auto_cmd',AMBER),('D1200',TEAL)] if self.speed else [(('path_mm','segment_mm','position_mm')[s.quantity.currentIndex()],BLUE)]
        vs=[row[k] for row in data for k,_ in keys if row[k] is not None]
        lo,hi=min([0]+vs),max([0]+vs)
        if lo==hi:hi=1
        x=lambda sec:l+(sec-start)*(r-l)/(end-start)
        y=lambda v:b-(v-lo)*(b-t)/(hi-lo)
        tick_count=4 if b-t>=105 else 2
        for i in range(tick_count+1):
            v=lo+(hi-lo)*i/tick_count
            p.setPen(QColor('#e4ecf5'));p.drawLine(QPointF(l,y(v)),QPointF(r,y(v)))
            p.setPen(QColor(MUTED));p.drawText(QRectF(0,y(v)-10,l-10,20),ALIGN.AlignRight|ALIGN.AlignVCenter,f'{v:.5g}')
        for i in range(7):
            sec=start+(end-start)*i/6
            p.setPen(QPen(QColor('#e6edf6'),1,Qt.DashLine));p.drawLine(QPointF(x(sec),t),QPointF(x(sec),b))
            p.setPen(QColor(MUTED));p.drawText(QRectF(x(sec)-27,b+4,54,18),Qt.AlignCenter,f'{sec:.1f}s')
        if not data:
            p.drawText(self.rect(),Qt.AlignCenter,'等待采样');return
        for row in data:
            if row['boundary']:
                p.setPen(QPen(QColor('#dcacb3'),1,Qt.DashLine))
                p.drawLine(QPointF(x(row['t_s']),t),QPointF(x(row['t_s']),b))
        for key,color in keys:
            path=QPainterPath();last=None
            def flush():
                if last is None:return
                if key not in ('auto_cmd','pulse_speed'):
                    fill=QPainterPath(path);fill.lineTo(last.x(),y(0));fill.lineTo(first.x(),y(0));fill.closeSubpath()
                    gradient=QLinearGradient(0,t,0,b);a=QColor(color);a.setAlpha(43);gradient.setColorAt(0,a);a.setAlpha(2);gradient.setColorAt(1,a)
                    p.fillPath(fill,gradient)
                pen=QPen(QColor(color),1.3 if key=='pulse_speed' else 2.2)
                if key=='auto_cmd':pen.setStyle(Qt.DashLine)
                p.setBrush(Qt.NoBrush);p.setPen(pen);p.drawPath(path)
                p.setBrush(QColor(color));p.drawEllipse(last,2.6,2.6)
            for row in data:
                if row[key] is None or row['boundary']:
                    flush();last=None;path=QPainterPath()
                if row[key] is None:continue
                point=QPointF(x(row['t_s']),y(row[key]))
                if last is None:first=point;path.moveTo(point)
                else:path.lineTo(point)
                last=point
            flush()
        if s.cursor is not None:
            row=min(data,key=lambda z:abs(z['t_s']-(start+s.cursor*(end-start))))
            xx=x(row['t_s']);p.setPen(QPen(QColor('#6e8fb6'),1,Qt.DashLine));p.drawLine(QPointF(xx,t),QPointF(xx,b))
            val=row[keys[-1][0]]
            text=f"{row['t_s']:.3f}s   {val:.2f} "+('mm/s' if self.speed else 'mm')
            tw=p.fontMetrics().horizontalAdvance(text)+20
            rect=QRectF(min(r-tw,max(l,xx-tw/2)),t+4,tw,25)
            p.setPen(Qt.NoPen);p.setBrush(QColor(NAVY));p.drawRoundedRect(rect,6,6)
            p.setPen(Qt.white);p.drawText(rect,Qt.AlignCenter,text)

class Studio(QWidget):
    def __init__(self,store=None):
        super().__init__()
        self.store=store or Store()
        self.active=self.store.load()
        self.setWindowTitle('环形导轨实验台  /  Rail Studio')
        self.setWindowIcon(icon('logo',BLUE,32));self.setObjectName('window')
        self.setStyleSheet(STYLE)
        self.setMinimumSize(980,655)
        area=QApplication.primaryScreen().availableGeometry()
        self.resize(min(area.width()-42,1440),min(area.height()-72,909))
        self.running=False;self.checked=None;self.folder=None;self.stop=Event()
        self.queue=SimpleQueue();self.rows=deque(maxlen=2700);self.cursor=None
        self.visible=[];self.bounds=(0,10);self.old_units=('mm','mm/s');self.preview=False
        self.mode='profile'
        outer=box(self,True,gap=0)
        top=QFrame();top.setObjectName('top');outer.addWidget(top)
        bar=box(top,gap=6);bar.setContentsMargins(23,13,23,13)
        bar.addWidget(badge('logo','#5de2cc',36))
        head=box(vertical=True,gap=0);head.addWidget(label('环形导轨实验台','name'));head.addWidget(label('RAIL STUDIO    /    DVP32ES3','sub'))
        bar.addLayout(head);bar.addStretch()
        self.nav={}
        self.navgroup=QButtonGroup(self)
        for i in (3,0,4,1,2):
            title=list(MODES)[i];mode=MODES[title]
            btn=button(title,lambda _,m=mode:self.select(m),'nav');btn.setCheckable(True)
            btn.setProperty('real',mode=='control');self.navgroup.addButton(btn);self.nav[mode]=btn
            bar.addWidget(btn)
        bar.addStretch();self.link=label('●  离线','pill');bar.addWidget(self.link)
        body=box(gap=16);body.setContentsMargins(18,16,18,10);outer.addLayout(body,1)
        sidebar=QFrame();sidebar.setObjectName('card');sidebar.setFixedWidth(320)
        body.addWidget(sidebar)
        side=box(sidebar,True,13,9)
        scroll=QScrollArea();scroll.setWidgetResizable(True);scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        form=QWidget();form.setStyleSheet('QWidget#params {background:white}');form.setObjectName('params')
        scroll.setWidget(form);side.addWidget(scroll,1)
        self.form=form
        f=box(form,True,3,8)
        title=box();title.addWidget(badge('tune'));title.addWidget(label('任务参数','title'));title.addStretch()
        self.preset=combo(['快捷预设','100 mm / 5 s','250 mm / 10 s','500 mm / 10 s','1000 mm / 20 s'])
        self.preset.activated.connect(self.load);title.addWidget(self.preset);f.addLayout(title)
        self.inputs=[]
        self.options=[]
        self.motion_widgets=[]
        self.pair=combo(PAIRS)
        self.options.append(self.pair)
        self.pair.currentIndexChanged.connect(self.refresh)
        def group(name,widget,show=True):
            row=QWidget();layout=box(row,True,gap=4)
            lab=label(name,'muted');layout.addWidget(lab)
            layout.addWidget(widget);f.addWidget(row)
            if show:self.motion_widgets.append(row)
            return row,lab
        group('控制方式',self.pair)
        self.dirgroup=QButtonGroup(self)
        direction=QWidget();d=box(direction)
        for i,text in enumerate(('正向  →','←  反向')):
            btn=button(text,self.refresh);btn.setCheckable(True)
            self.dirgroup.addButton(btn,i);d.addWidget(btn);self.options.append(btn)
        self.dirgroup.button(0).setChecked(True)
        group('运动方向',direction)
        self.lines=[];self.units=[]
        for i,(name,val,unit) in enumerate([('运动距离','500',DISTANCE),('运动时间','10',['s']),('运动速度','50',SPEED),('脉冲系数',str(self.active.k),['pulse/mm']),('提前停车','0.05',['s']),('单侧加减速时间','2',['s'])]):
            row=QWidget();line=box(row)
            edit=QLineEdit(val);edit.setMinimumWidth(65);edit.textEdited.connect(self.refresh)
            self.inputs.append(edit);line.addWidget(edit,1)
            if len(unit)>1:
                opt=combo(unit);opt.setFixedWidth(86);self.options.append(opt)
                opt.currentIndexChanged.connect(self.convert);self.units.append(opt)
            else:
                opt=label(unit[0],'muted');opt.setFixedWidth(84);opt.setAlignment(Qt.AlignCenter)
            line.addWidget(opt)
            self.lines.append(group(name,row,i!=3))
            if i==3:
                cal=self.lines[3][0].layout()
                self.cal_status=label('','muted')
                self.cal_status.setWordWrap(True)
                cal.addWidget(self.cal_status)
                buttons=box(gap=5)
                self.calibrate=button('校准',self.open_calibration,'small','tune')
                self.history=button('校准历史',self.open_history,'small')
                self.defaults=button('恢复默认',self.restore_default,'small')
                for w in (self.calibrate,self.history,self.defaults):buttons.addWidget(w,1)
                cal.addLayout(buttons)
        self.summary=label('','info');self.summary.setWordWrap(True);f.addWidget(self.summary)
        self.limit=label('软件上限 3 m/s    ·    实机调试 ≤ 50 mm/s','muted')
        self.limit.setWordWrap(True);f.addWidget(self.limit);f.addStretch()
        self.warning=label('','status');self.warning.setWordWrap(True);side.addWidget(self.warning)
        actions=box();self.go=button('',self.start,'primary','play','white')
        self.halt=button('停止',self.cancel,'stop','stop','#c43844');self.halt.setEnabled(False)
        actions.addWidget(self.go,2);actions.addWidget(self.halt,1);side.addLayout(actions)
        right=box(vertical=True,gap=12);body.addLayout(right,1)
        row=box(gap=10);right.addLayout(row);self.metrics=[];self.captions=[];self.suffixes=[]
        for name,symbol,col,unit in [('累计路程','path',BLUE,'mm'),('本段位移','arrow',BLUE,'mm'),('轴位置','target',BLUE,'mm'),('计算速度','speed',TEAL,'mm/s'),('自动指令','pulse',AMBER,'mm/s')]:
            tile=card(row,True,12,5,1);line=box(gap=5)
            caption=label(name,'muted');self.captions.append((caption,name))
            line.addWidget(badge(symbol,col));line.addWidget(caption);line.addStretch()
            tile.addLayout(line);val=label('—','reading');val.setMinimumWidth(30)
            val.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Preferred)
            suffix=label(unit,'unit');self.suffixes.append((suffix,unit))
            tile.addWidget(val);tile.addWidget(suffix);self.metrics.append(val)
        self.charts=[]
        self.quantity=combo(['累计路程','本段位移','轴位置']);self.quantity.setObjectName('small')
        self.quantity.currentIndexChanged.connect(self.redraw)
        self.period=combo(['最近 10 s','最近 30 s','最近 60 s']);self.period.setObjectName('small')
        self.period.currentIndexChanged.connect(self.redraw)
        for j in range(2):
            section=card(right,True,13,3,1)
            line=box();line.addWidget(badge('pulse' if j else 'chart',TEAL if j else BLUE))
            line.addWidget(label('速度对比' if j else '运动距离','title'))
            line.addWidget(label('mm/s' if j else 'mm','muted'));line.addStretch()
            if j:
                for text,col in [('脉冲差分','#8290a8'),('自动指令',AMBER),('D1200',TEAL)]:
                    lg=label('●  '+text,'muted');lg.setStyleSheet('color:'+col);line.addWidget(lg)
            else:
                self.source=label('','muted');line.addWidget(self.source);line.addWidget(self.quantity);line.addWidget(self.period)
            section.addLayout(line)
            plot=Chart(self,bool(j));section.addWidget(plot,1);self.charts.append(plot)
        bottom=card(right,True,12,8);line=box()
        line.addWidget(badge('chip'));line.addWidget(label('输入信号','title'))
        self.raw=label('','muted');line.addStretch();line.addWidget(self.raw)
        bottom.addLayout(line);bits=box(gap=6);bottom.addLayout(bits);self.bits=[]
        for i,text in enumerate(('原点','报警','急停','变速 A','变速 B','减速','加速')):
            b=label('');b.setAlignment(Qt.AlignCenter);b.setToolTip(SENSORS[i])
            bits.addWidget(b,1);self.bits.append((b,f'X{i}  {text}'))
        footer=box(gap=10);footer.setContentsMargins(21,0,20,12)
        outer.addLayout(footer)
        self.message=label('','status');self.message.setWordWrap(True);footer.addWidget(self.message,1)
        self.export=button('导出数据',self.save,'','save');self.report=button('实验报告',self.open_report,'','file')
        footer.addWidget(self.export);footer.addWidget(self.report)
        self.timer=QTimer(self);self.timer.timeout.connect(self.poll);self.timer.start(45)
        self.select('profile')

    def reload_calibration(self):
        self.checked=None
        self.active=self.store.load()
        self.inputs[3].setText(str(self.active.k))
        self.refresh()
        self.message.setText(f'当前系数 {self.active.k:.6f} pulse/mm  ·  {self.active.label}')

    def open_calibration(self):
        if self.running:return
        try:k=check_k(float(self.inputs[3].text()))
        except (ValueError,OverflowError):
            QMessageBox.warning(self,'系数无效','请先填写 45–60 pulse/mm 内的系数，或恢复默认。');return
        self.checked=None
        dialog=CalibrationDialog(self,self.store,k)
        if dialog.exec():self.reload_calibration()
        dialog.deleteLater()

    def open_history(self):
        if self.running:return
        try:dialog=HistoryDialog(self,self.store)
        except OSError as exc:
            QMessageBox.warning(self,'无法读取历史',str(exc));return
        if dialog.exec():self.reload_calibration()
        dialog.deleteLater()

    def restore_default(self):
        if self.running:return
        if not confirm(self,'恢复默认系数',
            f'当前输入 {self.inputs[3].text()} pulse/mm。恢复为 {NOMINAL} pulse/mm 并用于下次启动？\n校准历史将保留。'):return
        try:self.store.activate()
        except OSError as exc:
            QMessageBox.warning(self,'保存失败',str(exc));return
        self.reload_calibration()

    def select(self,mode):
        if self.running:return
        self.mode=mode;self.nav[mode].setChecked(True)
        self.folder=None;self.export.setEnabled(False);self.report.setEnabled(False)
        watch=mode in ('check','monitor')
        for w in self.motion_widgets:w.setVisible(not watch)
        self.lines[4][0].setVisible(mode in ('simulation','control'))
        self.lines[5][0].setVisible(mode=='profile')
        self.lines[3][0].setVisible(mode!='check')
        self.preset.setVisible(not watch)
        self.profile=mode=='profile'
        self.period.setVisible(not self.profile)
        for i,((cap,name),(suffix,unit)) in enumerate(zip(self.captions,self.suffixes)):
            cap.setText(['规划路程','目标位移','运动时长','平均速率','峰值速率'][i] if self.profile else name)
            suffix.setText('s' if self.profile and i==2 else unit)
        self.go.setText(dict(profile='生成曲线报告',simulation='运行模拟',control='确认实机运动',check='检查现场',monitor='开始监测')[mode])
        self.halt.setText('结束记录' if mode=='monitor' else '停止')
        self.link.setText('●  离线模式' if mode in ('profile','simulation') else '○  未连接')
        self.warning.setText(dict(profile='仅预览梯形轨迹，速度输入为平均值。',simulation='模拟原 PLC 逻辑，无设备通信。',monitor='仅记录，结束监测不会停止电机。',check='只读检查不会写入 PLC。',control='须有人值守。断线可能持续运动，软件停止不能替代现场急停。')[mode])
        self.warning.setStyleSheet('color:#a43227' if mode=='control' else 'color:#56708d')
        self.message.setStyleSheet('')
        self.message.setText('预览含起止各 0.5 秒静止段。悬停可查看同一时刻的距离与速度。' if self.profile else '距离按脉冲估算。悬停查看同一时刻的距离与速度。')
        self.rows.clear();self.preview=False
        self.refresh()

    def load(self,i):
        if not i:return
        self.pair.setCurrentIndex(0)
        for u in self.units:u.setCurrentIndex(0)
        d,t=self.preset.currentText().split(' / ')
        self.inputs[0].setText(d.split()[0]);self.inputs[1].setText(t.split()[0])
        self.preset.setCurrentIndex(0);self.refresh()

    def convert(self):
        new=tuple(u.currentText() for u in self.units)
        for i,idx,units in [(0,0,DISTANCE),(1,2,SPEED)]:
            if self.old_units[i]!=new[i]:
                try:self.inputs[idx].setText(f'{float(self.inputs[idx].text())*units[self.old_units[i]]/units[new[i]]:.12g}')
                except ValueError:self.inputs[idx].clear()
        self.old_units=new;self.refresh()

    def task(self):
        v=[w.text() for w in self.inputs]
        if self.mode=='check':return Task(100,5,self.active.k)
        k=float(v[3])
        if self.mode=='monitor':return Task(100,5,k)
        m=solve(self.pair.currentText(),*v[:3],*self.old_units,self.dirgroup.checkedId()==1)
        idx=(2,1,0)[self.pair.currentIndex()]
        vals=(abs(m.mm)/DISTANCE[self.old_units[0]],m.seconds,m.speed/SPEED[self.old_units[1]])
        self.inputs[idx].setText(f'{vals[idx]:.12g}')
        if self.profile:
            if not 1<=m.seconds<=120 or not 45<=k<=60:raise ValueError('规划时间 1–120 s，系数 45–60 pulse/mm')
            return Move(m.mm,m.seconds,float(v[5]),3000,1e9,k)
        return Task(m.mm,m.seconds,k,float(v[4]))

    def refresh(self,*_):
        if self.running:return
        try:temporary=float(self.inputs[3].text())!=self.active.k
        except ValueError:temporary=True
        self.cal_status.setText(self.active.warning or ('手动输入 · 仅本次有效' if temporary else self.active.label))
        self.cal_status.setStyleSheet('color:#ba2939' if self.active.warning else '')
        idx=(2,1,0)[self.pair.currentIndex()]
        for i,n in enumerate(['运动距离','运动时间','平均速度' if self.profile else '运动速度']):
            self.lines[i][1].setText(n+('    ·    自动计算' if idx==i else ''))
            self.inputs[i].setReadOnly(idx==i)
        self.inputs[idx].clear()
        self.rows.clear();self.preview=False
        self.folder=None;self.export.setEnabled(False);self.report.setEnabled(False)
        self.go.setEnabled(False)
        try:
            a=self.task();self.k=a.k
            if self.profile:
                self.planned=[abs(a.distance),a.distance,a.duration,abs(a.distance/a.duration),abs(a.peak)]
                text=f'峰值速度   {abs(a.peak):.2f} mm/s\n目标脉冲   {a.pulses:+,}'
                self.preview=True
                for row in demo(a,PERIOD):
                    self.append(row)
            elif self.mode in ('monitor','check'):
                text='192.168.1.5    /    TCP 502\n站号 1   ·   只读'+ ('\n目标 20 Hz，最长记录 60 分钟' if self.mode=='monitor' else '')
            else:text=f'频率   {a.hz:,} Hz\n目标脉冲   {a.sign*a.target:+,}'
            self.summary.setStyleSheet('');self.go.setEnabled(True)
        except (ValueError,OverflowError) as exc:
            text=str(exc) if not isinstance(exc,OverflowError) else '参数超出范围'
            if 'float' in text:text='请输入完整的数值'
            self.summary.setStyleSheet('color:#a6301c;background:#fff0e9')
        self.summary.setText(text)
        self.display()

    def append(self,row):
        if 'sample_id' not in row:enrich(row,self.rows[-1] if self.rows else None,self.k,PERIOD)
        self.rows.append(row)

    def redraw(self,*_):
        end=self.rows[-1]['t_s'] if self.rows else 0
        window=[10,30,60][self.period.currentIndex()]
        left=0 if self.preview or self.mode=='profile' else max(0,end-window)
        self.bounds=(left,max(end,left+1) if self.rows else window)
        self.visible=[r for r in self.rows if r['t_s']>=left]
        for chart in self.charts:chart.update()

    def display(self):
        row=self.rows[-1] if self.rows else {}
        for i,(w,k) in enumerate(zip(self.metrics,('path_mm','segment_mm','position_mm','D1200','auto_cmd'))):
            v=self.planned[i] if self.profile and row else row.get(k)
            w.setText('—' if v is None else f'{v:.2f}' if abs(v)<100000 else f'{v:.5g}')
        for i,(w,txt) in enumerate(self.bits):
            v=row.get(f'X{i}')
            fg,bg=('#bd3446','#fff0ef') if v and i in (1,2) else ('#007d68','#daf7ef') if v else ('#697b92','#f0f4f9')
            w.setText(('●  ' if v else '○  ')+txt)
            w.setStyleSheet(f'background:{bg};color:{fg};padding:5px 1px;border-radius:6px;font-size:12px')
        if row:
            self.raw.setText(f"D100  {row['D100']:,}    ·    M21  {row['M21']}    ·    #{row['sample_id']}    ·    {row['t_s']:.3f} s")
            self.raw.setToolTip('   '.join(f'{k} = {row[k]}' for k in ('D502','M500','SM460','D506','read_ms') if k in row))
            self.source.setText('离线预览  ·  合成数据' if self.preview else ('模拟数据' if row['pc_time']=='SIM' else row['pc_time'][11:23]))
        else:
            self.raw.setText('尚无采样');self.raw.setToolTip('');self.source.setText('等待数据')
        self.redraw()

    def start(self):
        if self.running:return
        mode=self.mode
        try:a=self.task()
        except (ValueError,OverflowError) as exc:
            QMessageBox.warning(self,'参数无效',str(exc));return
        if mode=='control':
            if self.active.warning:
                QMessageBox.warning(self,'请确认校准配置',self.active.warning);return
            if self.checked is None or time.monotonic()-self.checked>120:
                QMessageBox.warning(self,'尚未预检','请先在现场只读预检中通过检查，再于两分钟内启动一次。');return
            prompt=(f'192.168.1.5  /  站号 1\n位移 {a.mm:+g} mm，时长 {a.seconds:g} s，频率 {a.hz} Hz。\n'
                f'系数 {a.k:.6f} pulse/mm。会临时写 D502、M500 并触发 M11、M12。\n请核实设备、方向、行程及速度。确认无人同时操作、有人可独立停车。'
                '\n断线可能持续运动。确定下发本次实机命令？')
            if QMessageBox.warning(self,'实机运动确认',prompt,QMessageBox.Yes|QMessageBox.No,QMessageBox.No)!=QMessageBox.Yes:return
            if time.monotonic()-self.checked>120:
                self.message.setText('预检已过期，请重新检查。');return
        self.checked=None;self.running=True;self.stop.clear();self.k=a.k
        self.folder=None;self.rows.clear();self.preview=False;self.display()
        for w in (*self.nav.values(),self.form,self.export,self.report,self.go):w.setEnabled(False)
        self.halt.setEnabled(mode!='check')
        self.message.setText('准备中…')
        if mode in ('control','monitor','check'):self.link.setText('○  连接中')
        def run():
            try:self.queue.put(trial(mode,a,self.stop,self.queue.put))
            except Exception as exc:self.queue.put((None,dict(error=f'连接或保存失败：{exc}。请核实现场状态。')))
        Thread(target=run,daemon=False).start()

    def cancel(self):
        self.stop.set()
        self.message.setText('正在保存，不会停止电机。' if self.mode=='monitor' else '已请求停止，请确认现场状态。')

    def poll(self):
        dirty=False
        while not self.queue.empty():
            item=self.queue.get()
            if isinstance(item,tuple):
                self.folder,info=item
                self.running=False
                for w in (*self.nav.values(),self.form,self.go):w.setEnabled(True)
                self.halt.setEnabled(False)
                if self.folder:
                    self.report.setEnabled((self.folder/'index.html').exists())
                    csv=self.folder/'samples.csv'
                    self.export.setEnabled(csv.exists() and csv.stat().st_size>0)
                if self.mode in ('control','monitor','check'):self.link.setText('○  未连接')
                text=info.get('error','')
                if text:
                    if info.get('commands') and not info.get('stop_confirmed'):text+=' 请立即现场确认停机及参数。'
                elif self.mode=='check':
                    self.checked=time.monotonic();text='只读预检通过。未测试写入或实际停车能力。'
                elif self.mode=='monitor':text='只读监测结束。停止记录不会停止电机。'
                elif self.mode=='profile':text=info['summary']
                else:
                    v=info['result']
                    text=f"已确认静止   ·   位移 {v['position_mm']:.2f} mm   ·   脉冲窗口 {v['pulse_window_s']:.3f} s   ·   估算偏差 {v['error_mm']:+.2f} mm / {v['time_error_s']:+.3f} s"
                self.message.setStyleSheet('color:#ba2939;font-weight:bold' if info.get('error') else '')
                self.message.setText(text)
            elif 'issue' in item:
                self.message.setText(item['issue'])
            else:
                self.append(item);dirty=True
        if dirty:
            if self.running and not self.stop.is_set():
                r=self.rows[-1]
                if r['pc_time']!='SIM':self.link.setText('●  PLC 在线')
                self.message.setText(f"{r.get('phase','采集')}   ·   {r['pc_time']}    /    {r['read_ms']:.1f} ms 每轮    /    距离按脉冲估算")
            self.display()

    def save(self):
        if self.running or not self.folder:return
        dest,kind=QFileDialog.getSaveFileName(self,'导出带时间戳的数据',str(self.folder.parent/self.folder.name),'完整报告 (*.zip);;采样数据 (*.csv)')
        if not dest:return
        path=Path(dest)
        if not path.suffix:path=path.with_suffix('.csv' if 'csv' in kind else '.zip')
        try:
            export_files(self.folder,path)
            self.message.setText('已导出  '+str(path))
        except (OSError,ValueError) as exc:QMessageBox.warning(self,'导出失败',str(exc))

    def open_report(self):
        if not self.running and self.folder:webbrowser.open((self.folder/'index.html').resolve().as_uri())

    def closeEvent(self,e):
        if self.running:self.cancel();e.ignore()
        else:e.accept()


if __name__=='__main__':
    application=QApplication(sys.argv)
    application.setStyle('Fusion')
    screen=Studio()
    screen.show()
    sys.exit(application.exec())

