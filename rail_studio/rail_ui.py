"""Qt desktop frontend. Uses the existing task validator, session and recorder."""
import json
import sys
import time
import webbrowser
from collections import deque
from dataclasses import replace
from math import atan2,ceil,cos,degrees,isfinite,pi,sin
from pathlib import Path
from queue import SimpleQueue
from threading import Event,Thread
from PySide6.QtCore import Qt,QTimer,QRectF,QPointF,QSize,QUrl,Signal,QSignalBlocker
from PySide6.QtGui import QColor,QFont,QPainter,QPainterPath,QPen,QLinearGradient,QPixmap,QIcon,QDesktopServices,QTransform
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (QApplication,QWidget,QLabel,QFrame,QPushButton,QVBoxLayout,
    QHBoxLayout,QComboBox,QLineEdit,QMessageBox,QFileDialog,QButtonGroup,QScrollArea,QSizePolicy,QMenu,QCheckBox)
from rail_studio.console_rail import trial,export_files,ROOT,speed_summary,single_writer
from rail_studio.joint import find_ready, JointError
from rail_studio.original_control import Task,PERIOD,ZONE_KEYS,RESET_FAULTS,connect,reset_selector_fault
from rail_studio.experiment import Move,enrich,SENSORS
from rail_studio.limits import PAIRS,DISTANCE,SPEED,TIME,MAX_SEGMENT_MM,MAX_MM_S,MAX_CURVE_MM_S,MIN_HZ,max_command_hz,solve
from rail_studio.calibration import Store, NOMINAL, check_k, write_json
from rail_studio.calibration_ui import CalibrationDialog, HistoryDialog, confirm
from rail_studio.zone_ui import SpeedDialog
from rail_studio.track import SENSORS as TRACK_SENSORS, FAULT, fault_message
from rail_studio.diagnostic_ui import DiagnosticDialog
from rail_studio.network import NetworkSession
from rail_studio.network_ui import NetworkDialog
from rail_studio.plc_link import IP, PORT, LinkError, read_limit_ms

MAPPED = '原厂双速 · 四区映射'
FOUR_ZONE = '原厂四区'
SELECTOR = 'PLC 双速 · 起点选档'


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
'pin':'<path d="M20 10c0 5-8 12-8 12S4 15 4 10a8 8 0 1 1 16 0Z"/><circle cx="12" cy="10" r="2.7"/>',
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
    b=QPushButton(text);b.setObjectName(kind);b.setCursor(Qt.PointingHandCursor)
    if fn is not None:b.clicked.connect(fn)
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
#pill {background:#eaf2ff;color:#2253aa;border-radius:7px;padding:5px 10px;font-size:12px}
#endpoint {color:#b7c9dc;font:14px 'Consolas'}
#heading {font-weight:bold;font-size:17px;color:#132945}
#value {font:bold 34px 'Consolas';color:#122944}
#note {color:#4d6480;font-size:13px}
#check {border:1px solid #b4cbee;color:#1858bd;background:#edf4ff;font-weight:bold;padding:8px}
#check:hover {background:#daeaff}
#check:disabled {background:#f3f6fb;color:#8a9db7;border-color:#dae4ef}
QMenu {background:white;border:1px solid #dbe4ef;padding:5px}
QMenu::item {padding:8px 24px 8px 14px;border-radius:4px}
QMenu::item:selected {background:#eaf2ff;color:#1245a7}
QMenu::separator {height:1px;background:#e1eaf4;margin:5px}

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
#nav:checked {background:#265fd1;color:white}
#nav:disabled:!checked {color:#7489a1}
#nav::menu-indicator {image:none}
#stop:enabled {background:#b52d3a;color:white;border-color:#a62734;font-weight:700}
#stop:hover:enabled {background:#a02231}
#small {font-size:12px;padding:3px 10px;min-height:18px}
QScrollArea {border:none;background:transparent}
QToolTip {background:#162a41;color:white;padding:4px}
"""

class NumberLabel(QLabel):
    """Keep signs and decimal digits visible in narrow metric cards."""
    def paintEvent(self,event):
        width=self.fontMetrics().horizontalAdvance(self.text())
        if width<=self.width():
            super().paintEvent(event)
            return
        painter=QPainter(self)
        factor=self.width()/(width+2)
        painter.scale(factor,factor)
        painter.setPen(QColor(NAVY))
        painter.drawText(QRectF(0,0,width+2,self.height()/factor),Qt.AlignVCenter,self.text())


class Chart(QWidget):
    def __init__(self,owner,speed=False):
        super().__init__()
        self.host=owner;self.speed=speed
        self.setMinimumHeight(68)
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

class WallRail:
    """The upper straight and the wall-side half of each bend, in widget coordinates."""
    # Approximate spacing from the S1–S4 trigger record, for the drawing only.
    sensors = (('S1', 'X5', 0), ('S2', 'X4', 1360/3051),
               ('S3', 'X3', 1840/3051), ('S4', 'X6', 1))

    def __init__(self, width, height):
        # Leave room above for S1–S4 and below for Tx/AWG and the marker controls.
        w, h = min(width * .88, 660), min(height - 108, 154)
        self.rect = QRectF((width-w)/2, min((height-h-14)/2, height-h-75), w, h)
        self.radius = h/2
        self.left = self.rect.left() + self.radius
        self.span = w - h

    def opposite(self, point):
        return self.rect.center()*2 - point

    def project(self, point):
        # Store a fraction along the straight and a signed angle at either end.
        # Both stay fixed when the window changes size.
        dx = point.x() - self.left
        if 0 <= dx <= self.span:
            return dx/self.span, 0
        u = 0 if dx < 0 else 1
        return u, atan2(dx - u*self.span, max(0, self.rect.center().y()-point.y()))

    def point(self, u, angle=0):
        return QPointF(self.left + u*self.span + self.radius*sin(angle),
                       self.rect.center().y() - self.radius*cos(angle))

    @classmethod
    def on_straight(cls, marker):
        if marker is None:return False
        u,angle=marker
        return angle==0 and 0<u<1 and all(abs(u-pos)>.02 for _,_,pos in cls.sensors)

    @classmethod
    def describe(cls, marker, task):
        """Return the marked section and the next wall sensor, if unambiguous."""
        u, angle = marker
        # The two tolerances are visual margins, unrelated to the PLC inputs.
        if abs(angle) > .15:
            section = '左弯 · S1 左侧' if angle < 0 else '右弯 · S4 右侧'
            if angle * task.sign < 0:
                return section, ''
            index = 0 if angle < 0 else 3
        else:
            for name, pin, pos in cls.sensors:
                if abs(u-pos) <= .02:
                    return f'{name} / {pin} 附近', '请现场核对'
            right = next(i for i, (_, _, pos) in enumerate(cls.sensors) if u < pos)
            section = f'{cls.sensors[right-1][0]} – {cls.sensors[right][0]}'
            index = right-1 if task.sign > 0 else right
        name, pin, _ = cls.sensors[index]
        if index in (0, 3):
            role = '出弯' if angle else '入弯'
        elif task.two_speed:
            role = '直线速度'
        else:
            role = 'B 区' if index == 1 else 'A 区'
        direction = '向左' if task.sign > 0 else '向右'
        return section, f'{direction}先到 {name} / {pin}（{role}）'


class TravelPlan(QWidget):
    """Motion preview with a manual wall-side position estimate."""
    marker_changed=Signal()
    reverse_requested=Signal()
    handle_rect = QRectF(-15,-10,30,20)
    def __init__(self):
        super().__init__()
        self.task=None
        self.profile=None
        self.setMinimumHeight(145)
        self.setMouseTracking(True)
        self.marker = None
        self.drag_near = None
        self.tx_pin = icon('pin','white',16)
        self.marker_bar = QWidget()
        self.marker_bar.setToolTip('拖动任一方框标记位置，右键单击方框切换方向。区间按靠墙平台显示。')
        row = box(self.marker_bar, gap=12)
        row.addStretch()
        self.marker_caption = label('手动估计 · 不改变起步速度', 'muted')
        row.addWidget(self.marker_caption)
        self.marker_section = label()
        self.marker_section.setStyleSheet('background:#ffebd2;color:#904300;font-weight:bold;'
                                         'border-radius:6px;padding:4px 9px')
        row.addWidget(self.marker_section)
        self.marker_text = label()
        row.addWidget(self.marker_text)
        self.clear_mark = button('清除标记', self.clear_marker, 'small')
        row.addWidget(self.clear_mark)
        row.addStretch()
        layout = box(self, True, margin=9)
        layout.addStretch()
        layout.addWidget(self.marker_bar)
        self.marker_bar.hide()

    def set_task(self, task):
        self.profile = task if isinstance(task, Move) else None
        self.task = task if isinstance(task, Task) else None
        self.drag_near = None
        self.unsetCursor()
        ring = bool(self.task and self.task.ring)
        self.marker_bar.setVisible(ring)
        if ring:
            self.update_marker()
        else:
            self.update()

    def clear_marker(self):
        if self.marker is None:return
        self.marker = None
        self.update_marker()
        self.marker_changed.emit()

    def update_marker(self):
        for widget in (self.marker_caption, self.marker_section, self.clear_mark):
            widget.setVisible(self.marker is not None)
        if self.marker is None:
            self.marker_text.setText('未标记 · 弯道档起步    ·    点击轨道或拖动任一方框，右键方框换向')
        else:
            section, hint = WallRail.describe(self.marker, self.task)
            gear='直线档请求' if WallRail.on_straight(self.marker) else '弯道档起步'
            self.marker_caption.setText(gear if self.task.uses_selector else '仅记录 · 不改变起步速度')
            self.marker_section.setText(section)
            self.marker_text.setText(hint)
        self.update()

    def wall_rail(self):
        return WallRail(self.width(), self.height())

    def handles(self, rail):
        u, angle = self.marker or (.52, 0)
        wall = rail.point(u, angle)
        for near, center in ((False, wall), (True, rail.opposite(wall))):
            transform = QTransform.fromTranslate(center.x(), center.y())
            yield near, transform.rotate(degrees(angle) + (180 if near else 0))

    def side_at(self, point, handles_only=False):
        rail = self.wall_rail()
        for near, transform in self.handles(rail):
            if self.handle_rect.contains(transform.inverted()[0].map(point)):
                return near
        if handles_only:return None
        near = point.y() > rail.rect.center().y()
        if near:point = rail.opposite(point)
        if (rail.point(*rail.project(point)) - point).manhattanLength() <= 21:
            return near

    def mark_at(self, point):
        rail = self.wall_rail()
        self.marker = rail.project(rail.opposite(point) if self.drag_near else point)
        self.update_marker()
        self.marker_changed.emit()

    def mousePressEvent(self, event):
        if not (self.task and self.task.ring):return
        if event.button() == Qt.RightButton:
            if self.side_at(event.position(), handles_only=True) is not None:
                self.reverse_requested.emit()
        elif event.button() == Qt.LeftButton:
            self.drag_near = self.side_at(event.position())
            if self.drag_near is None:return
            self.setCursor(Qt.ClosedHandCursor)
            self.mark_at(event.position())

    def mouseMoveEvent(self, event):
        if self.drag_near is not None:
            self.mark_at(event.position())
        elif self.task and self.task.ring:
            self.setCursor(Qt.OpenHandCursor if self.side_at(event.position()) is not None else Qt.ArrowCursor)

    def mouseReleaseEvent(self, event):
        if self.drag_near is not None and event.button() == Qt.LeftButton:
            self.mark_at(event.position())
            self.drag_near = None
            self.setCursor(Qt.OpenHandCursor if self.side_at(event.position()) is not None else Qt.ArrowCursor)

    def draw_transmitter(self,p,rail):
        # Fixed physical landmark on the near side, independent of travel direction.
        p.save()
        font=p.font()
        font.setWeight(QFont.DemiBold)
        p.setFont(font)
        text='Tx/AWG'
        width=p.fontMetrics().horizontalAdvance(text)+38
        anchor=rail.point(1,5*pi/6)
        tip=QPointF(anchor.x()+12,rail.rect.bottom()+12)
        tag=QRectF(min(tip.x()-width/2,self.width()-width-10),tip.y(),width,24)
        p.setPen(QPen(QColor('#6586b3'),1.5))
        p.drawLine(anchor+QPointF(3,5),tip)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor('#214876'))
        p.drawRoundedRect(tag,7,7)
        self.tx_pin.paint(p,round(tag.left())+8,round(tag.top())+4,16,16)
        p.setPen(Qt.white)
        p.drawText(tag.adjusted(28,0,-10,0),Qt.AlignCenter,text)
        p.restore()

    def paintEvent(self,event):
        p=QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor('#f4f8fe'))
        p.drawRoundedRect(QRectF(self.rect()),12,12)
        if self.profile:
            move=self.profile
            left,right,top,bottom=40,self.width()-40,48,self.height()-42
            ramp=(right-left)*move.ramp/move.duration
            p.setPen(QPen(QColor('#c5d8ed'),1))
            p.drawLine(QPointF(left,bottom),QPointF(right,bottom))
            p.setPen(QPen(QColor(BLUE),3))
            p.drawPolyline([QPointF(left,bottom),QPointF(left+ramp,top),
                            QPointF(right-ramp,top),QPointF(right,bottom)])
            p.setPen(QColor(NAVY))
            p.drawText(QRectF(0,10,self.width(),30),Qt.AlignCenter,f'峰速 {abs(move.peak):.5g} mm/s')
            p.drawText(QRectF(left,bottom,80,32),Qt.AlignLeft|Qt.AlignVCenter,'0 s')
            p.drawText(QRectF(right-120,bottom,120,32),Qt.AlignRight|Qt.AlignVCenter,f'{move.duration:g} s')
            return
        a=self.task
        if not a:
            p.setPen(QColor(MUTED))
            p.drawText(self.rect(),Qt.AlignCenter,"请检查左侧运动参数")
            return
        if a.ring:
            rail = self.wall_rail()
            y = rail.rect.center().y()
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor(TEAL if a.two_speed else '#c5d8ed'),10))
            p.drawRoundedRect(rail.rect,rail.radius,rail.radius)
            p.setPen(QPen(QColor(BLUE),10 if a.two_speed else 4,Qt.SolidLine,Qt.FlatCap))
            p.drawLine(rail.point(0),rail.point(1))
            cy=rail.rect.bottom()
            p.drawLine(QPointF(rail.left,cy),QPointF(rail.left+rail.span,cy))
            self.draw_transmitter(p,rail)

            for name, pin, u in rail.sensors:
                point = rail.point(u)
                p.setPen(QColor(NAVY))
                p.drawText(QRectF(point.x()-40,point.y()-32,80,19),Qt.AlignCenter,f'{name} · {pin}')
                p.setBrush(QColor(NAVY))
                p.setPen(QPen(Qt.white,1.5))
                p.drawEllipse(point,5,5)

            # The unmarked handle only shows direction. Orange indicates a manual mark.
            marked = self.marker is not None
            p.setPen(QPen(QColor('white' if marked else BLUE),2,Qt.SolidLine,Qt.RoundCap))
            p.setBrush(QColor(AMBER if marked else 'white'))
            for _, transform in self.handles(rail):
                p.save()
                p.setWorldTransform(transform, True)
                p.drawRoundedRect(self.handle_rect,6,6)
                p.drawLine(-7,0,7,0)
                for dy in (-5,5):
                    p.drawLine(-7*a.sign,0,-a.sign,dy)
                p.restore()
            p.setPen(QColor(NAVY))
            direction='正向' if a.sign>0 else '反向'
            end='到距离停车' if a.stop_by=='distance' else '到时间停车'
            title=f'{direction}环形运行    ·    {end}'
            detail=(f'直线 {a.speed:g} mm/s    ·    弯道 {a.curve_speed:g} mm/s'
                    if a.two_speed else '弯道与 A / B 区按 PLC 设定切换速度')
            if rail.rect.height()<68:
                p.drawText(rail.rect,Qt.AlignCenter,f'{title}    ·    {detail}')
            else:
                p.drawText(QRectF(0,y-23,self.width(),22),Qt.AlignCenter,title)
                p.setPen(QColor(MUTED))
                p.drawText(QRectF(0,y+1,self.width(),22),Qt.AlignCenter,detail)
            return
        left,right=68,self.width()-68
        y=self.height()/2-3
        start,end=(left,right) if a.mm>0 else (right,left)
        for i in range(41):
            x=left+i*(right-left)/40
            major=i%10==0
            height=18 if major else 10 if i%5==0 else 6
            p.setPen(QColor('#c7d6ea' if major else '#d8e4f3'))
            p.drawLine(QPointF(x,y+14),QPointF(x,y+14+height))
            if major and 0<i<40:
                p.setPen(QColor(MUTED))
                value=abs(a.mm)*i/40+(a.mm if a.mm<0 else 0)
                p.drawText(QRectF(x-45,y+33,90,22),Qt.AlignCenter,f'{value:.5g}')
        p.setPen(QPen(QColor('#d6e4f6'),10,Qt.SolidLine,Qt.RoundCap))
        p.drawLine(QPointF(left-28,y),QPointF(right+28,y))
        p.setPen(QPen(QColor(BLUE),4,Qt.SolidLine,Qt.RoundCap))
        p.drawLine(QPointF(start,y),QPointF(end,y))
        p.setBrush(Qt.white)
        p.drawEllipse(QPointF(start,y),7,7)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(BLUE))
        p.drawEllipse(QPointF(end,y),9,9)
        p.setBrush(Qt.white)
        p.drawEllipse(QPointF(end,y),3,3)
        p.setPen(QPen(QColor(BLUE),3,Qt.SolidLine,Qt.RoundCap))
        for sign in (-1,1):
            x=self.width()/2
            p.drawLine(QPointF(x-a.sign*10,y+sign*9),QPointF(x,y))
        font=p.font()
        font.setBold(True)
        p.setFont(font)
        for x,title,caption,color in [(start,'起点','0 mm',NAVY),(end,'目标',f'{a.mm:+.5g} mm',BLUE)]:
            p.setPen(QColor(color))
            p.drawText(QRectF(x-66,y-48,132,24),Qt.AlignCenter,title)
            p.drawText(QRectF(x-66,y+33,132,22),Qt.AlignCenter,caption)
        p.drawText(QRectF(0,y-48,self.width(),24),Qt.AlignCenter,'正向  →' if a.mm>0 else '←  反向')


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
        self.check_folder=None
        self.queue=SimpleQueue();self.rows=deque(maxlen=2700);self.cursor=None
        self.visible=[];self.bounds=(0,10);self.old_units=('mm','mm/s');self.old_time='秒'
        self.mode='control'
        self.job=None
        self.checked_zones=()
        self.checked_inputs=()
        self.checked_position=None
        self.suggested_hz=None
        self.issue=''
        self.last_read=None
        self.slow_poll=False
        self.link_state='尚未检查'
        self.link_color=MUTED
        self.valid=False
        outer=box(self,True,gap=0)
        top=QFrame();top.setObjectName('top');outer.addWidget(top)
        bar=box(top,gap=7);bar.setContentsMargins(21,12,21,12)
        bar.addWidget(badge('logo','#5de2cc',36))
        head=box(vertical=True,gap=0)
        head.addWidget(label('环形导轨实验台','name'))
        head.addWidget(label('RAIL STUDIO    /    DVP32ES3','sub'))
        bar.addLayout(head);bar.addSpacing(24)
        self.nav={}
        for mode,title in [('control','运动控制'),('monitor','实时监测')]:
            btn=button(title,lambda _,m=mode:self.select(m),'nav')
            btn.setCheckable(True)
            self.nav[mode]=btn
            bar.addWidget(btn)
        self.calibrate=button('距离校准',self.open_calibration,'nav')
        bar.addWidget(self.calibrate)
        self.tools=button('更多工具  ▾',None,'nav')
        self.menu=QMenu(self.tools)
        self.tools.setMenu(self.menu)
        self.zone_button=self.menu.addAction('设备速度设置',self.open_speeds)
        self.history=self.menu.addAction('校准历史',self.open_history)
        self.defaults=self.menu.addAction('恢复默认系数',self.restore_default)
        self.menu.addSeparator()
        self.menu.addAction('离线梯形规划',lambda: self.select('profile'))
        bar.addWidget(self.tools);bar.addStretch()
        bar.addWidget(badge('chip','#9fb8da',19))
        bar.addWidget(label(f'{IP}:{PORT}   /   ID 1','endpoint'))
        body=box(gap=14);body.setContentsMargins(16,14,16,10);outer.addLayout(body,1)
        self.setup_sidebar(body)
        right=box(vertical=True,gap=10);body.addLayout(right,1)
        status=card(right,False,11,10)
        status.addWidget(badge('pulse',BLUE,20))
        self.link=label('','title')
        self.read_info=label('','muted')
        self.read_info.setWordWrap(True)
        status.addWidget(self.link)
        status.addWidget(self.read_info,1)
        self.network=NetworkSession()
        self.network_button=button('导轨网络',self.open_network,'small')
        status.addWidget(self.network_button)
        self.diagnostic=button('通信诊断',self.open_diagnostic,'small')
        status.addWidget(self.diagnostic)
        self.setup_plan(right)
        self.graphs=QWidget()
        right.addWidget(self.graphs,1)
        content=right
        right=box(self.graphs,True,gap=10)
        row=box(gap=10);right.addLayout(row);self.metrics=[]
        for name,symbol,col,unit in [('累计路程','path',BLUE,'mm'),('本段位移','arrow',BLUE,'mm'),('轴位置','target',BLUE,'mm'),('计算速度','speed',TEAL,'mm/s'),('自动指令','pulse',AMBER,'mm/s')]:
            tile=card(row,True,10,4,1);line=box(gap=5)
            caption=label(name,'muted')
            line.addWidget(badge(symbol,col));line.addWidget(caption);line.addStretch()
            tile.addLayout(line);val=NumberLabel('—');val.setObjectName('reading')
            val.setMinimumWidth(30)
            val.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Preferred)
            suffix=label(unit,'unit')
            tile.addWidget(val);tile.addWidget(suffix);self.metrics.append(val)
        self.charts=[]
        self.quantity=combo(['累计路程','本段位移','轴位置']);self.quantity.setObjectName('small')
        self.quantity.currentIndexChanged.connect(self.redraw)
        self.period=combo(['最近 10 s','最近 30 s','最近 60 s']);self.period.setObjectName('small')
        self.period.currentIndexChanged.connect(self.redraw)
        for j in range(2):
            section=card(right,True,10,3,1)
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
        bottom=card(content,True,12,8);line=box()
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
        self.records=button('记录目录',self.open_records,'','path')
        footer.addWidget(self.records);footer.addWidget(self.export);footer.addWidget(self.report)
        self.timer=QTimer(self);self.timer.timeout.connect(self.poll);self.timer.start(45)
        self.select('control')
        self.motion_file=self.store.root/'motion.json'
        self.motion_choices=dict(route=self.route,pair=self.pair,strategy=self.strategy,
                                 distance_unit=self.units[0],speed_unit=self.units[1],time_unit=self.time_unit)
        self.motion_fields=dict(distance=self.inputs[0],time=self.inputs[1],speed=self.inputs[2],
                                curve_speed=self.curve_speed,lead=self.inputs[4])
        self.restore_motion()

    def motion_values(self):
        # Only form inputs belong here. Calibration and live state have separate lifetimes.
        return {**{key:w.currentText() for key,w in self.motion_choices.items()},
                **{key:w.text().strip() for key,w in self.motion_fields.items()},
                'reverse':self.dirgroup.checkedId()==1,'expanded':self.advanced.isChecked()}

    def apply_motion(self,values):
        # Restore numbers in their original units, without triggering convert() mid-load.
        for key,w in self.motion_choices.items():
            if w.findText(values[key])<0:raise ValueError(key)
            with QSignalBlocker(w):w.setCurrentText(values[key])
        self.old_units=tuple(w.currentText() for w in self.units)
        self.old_time=self.time_unit.currentText()
        for key,w in self.motion_fields.items():
            if not isfinite(float(values[key])):raise ValueError(key)
            with QSignalBlocker(w):w.setText(values[key])
        self.dirgroup.button(int(values['reverse'])).setChecked(True)
        self.advanced.setChecked(values['expanded'])
        self.refresh()

    def restore_motion(self):
        self.saved_motion=self.motion_values()
        try:
            values=json.loads(self.motion_file.read_text(encoding='utf8'))
            if not isinstance(values,dict) or any(type(values.get(k)) is not type(v)
                                                  for k,v in self.saved_motion.items()):
                raise ValueError('运动参数格式无效')
            self.apply_motion(values)
            if not self.valid:raise ValueError('运动参数无效')
        except FileNotFoundError:
            return
        except (OSError,ValueError,OverflowError):
            self.apply_motion(self.saved_motion)
            self.message.setText('上次的运动参数无法使用，已恢复默认值。请核对参数和方向。')
        else:
            self.saved_motion=self.motion_values()
            self.message.setText('已恢复上次的运动参数。请核对方向、速度和起点，重新预检。')

    def save_motion(self):
        if self.mode!='control' or not self.valid:return
        values=self.motion_values()
        # Switching away from dual speed can leave an unfinished curve entry hidden.
        if not self.two_speed:
            try:curve=float(values['curve_speed'])
            except ValueError:curve=0
            if not 0<curve<=MAX_CURVE_MM_S:values['curve_speed']=self.saved_motion['curve_speed']
        if values==self.saved_motion:return
        try:
            write_json(self.motion_file,values)
            self.saved_motion=values
        except OSError as exc:
            print(f'无法保存运动参数：{exc}',file=sys.stderr)

    def setup_sidebar(self,body):
        panel=QFrame();panel.setObjectName('card');panel.setFixedWidth(338)
        body.addWidget(panel)
        side=box(panel,True,15,10)
        title=box()
        title.addWidget(badge('tune'))
        self.title=label('','heading')
        title.addWidget(self.title);title.addStretch()
        self.preset=combo(['快捷预设','100 mm / 5 s','200 mm / 10 s','250 mm / 10 s','500 mm / 10 s','1000 mm / 20 s','500 mm / 2.5 s','3000 mm / 1 s'])
        self.preset.setObjectName('small')
        self.preset.activated.connect(self.load)
        title.addWidget(self.preset);side.addLayout(title)

        scroll=QScrollArea();scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.form=QWidget()
        self.form.setStyleSheet('QWidget#params {background:white}');self.form.setObjectName('params')
        scroll.setWidget(self.form);side.addWidget(scroll,1)
        f=box(self.form,True,1,10)
        self.monitor_hint=label('记录触摸屏操作时的距离、速度和输入信号。\n\n目标采样率 20 Hz，最长 60 分钟，记录自动保存在 runs 目录。','info')
        self.monitor_hint.setWordWrap(True)
        f.addWidget(self.monitor_hint)
        self.motion_widgets=[]
        def group(name,widget):
            row=QWidget();layout=box(row,gap=6)
            lab=label(name,'status');lab.setFixedWidth(72)
            layout.addWidget(lab)
            layout.addWidget(widget,1);f.addWidget(row)
            return row,lab
        self.route=combo(['单段  ·  距离或时间先到','环形  ·  到距离停车','环形  ·  到时间停车'])
        self.route_row=group('运行方式',self.route)[0]
        self.route.currentIndexChanged.connect(self.change_route)
        self.dirgroup=QButtonGroup(self)
        direction=QWidget();d=box(direction,gap=5)
        for i,text in enumerate(('正向  →','←  反向')):
            btn=button(text,self.refresh);btn.setCheckable(True)
            self.dirgroup.addButton(btn,i);d.addWidget(btn)
        self.dirgroup.button(0).setChecked(True)
        direction_row,self.dir_label=group('运动方向',direction)
        self.motion_widgets.append(direction_row)
        self.pair=combo(PAIRS)
        self.pair.setCurrentIndex(1)
        self.pair.currentIndexChanged.connect(self.refresh)
        self.pair_row=group('输入方式',self.pair)[0]
        self.motion_widgets.append(self.pair_row)
        self.lines=[];self.units=[];self.inputs=[]
        fields=[('运动距离','200',DISTANCE),('运动时间','10',TIME),('运动速度','20',SPEED),
                ('脉冲系数',str(self.active.k),['pulse/mm']),('提前停车','0.05',['s']),('单侧加减速','2',['s'])]
        for name,val,unit in fields:
            row=QWidget();line=box(row,gap=5)
            edit=QLineEdit(val);edit.setMinimumWidth(50);edit.textEdited.connect(self.refresh)
            self.inputs.append(edit);line.addWidget(edit,1)
            if unit is TIME:
                opt=self.time_unit=combo(TIME)
                opt.currentIndexChanged.connect(self.convert)
            elif len(unit)>1:
                opt=combo(unit);self.units.append(opt)
                opt.currentIndexChanged.connect(self.convert)
            else:
                opt=label(unit[0],'muted');opt.setAlignment(Qt.AlignCenter)
            opt.setFixedWidth(78);line.addWidget(opt)
            self.lines.append(group(name,row))
        self.motion_widgets.extend(row for row,_ in self.lines[:3])
        # Put the derived time below the two inputs for the default distance/speed pair.
        f.insertWidget(f.indexOf(self.lines[1][0]),self.lines[2][0])
        curve_field=QWidget()
        curve_layout=box(curve_field,gap=5)
        self.curve_speed=QLineEdit('10')
        self.curve_speed.setMinimumWidth(50)
        self.curve_speed.textChanged.connect(self.refresh)
        curve_layout.addWidget(self.curve_speed,1)
        curve_unit=label('mm/s','muted')
        curve_unit.setFixedWidth(78);curve_unit.setAlignment(Qt.AlignCenter)
        curve_layout.addWidget(curve_unit)
        self.curve_row=group('弯道速度',curve_field)[0]
        f.insertWidget(f.indexOf(self.lines[1][0]),self.curve_row)
        self.curve_preset=button('填入低速对照值',self.load_curve_preset,'small')
        self.curve_preset.setToolTip('直线 40 mm/s，弯道 10 mm/s。保留方向和时长，不启动设备。')
        f.insertWidget(f.indexOf(self.lines[1][0])+1,self.curve_preset)
        self.advanced=button('更多参数',self.toggle_advanced,'small')
        self.advanced.setCheckable(True)
        f.insertWidget(f.indexOf(self.lines[3][0]),self.advanced)
        self.strategy=combo([SELECTOR,MAPPED,FOUR_ZONE])
        self.strategy_row=group('速度控制',self.strategy)[0]
        f.insertWidget(f.indexOf(self.lines[3][0]),self.strategy_row)
        self.strategy.currentIndexChanged.connect(self.change_route)
        self.cal_status=label('','muted');self.cal_status.setWordWrap(True)
        f.addWidget(self.cal_status)
        self.summary=label('','info');self.summary.setWordWrap(True);f.addWidget(self.summary)
        self.adopt=button('使用上次读取的弯后速度',self.adopt_straight,'small')
        self.adopt.hide()
        f.addWidget(self.adopt)
        self.limit=label('','muted');self.limit.setWordWrap(True);f.addWidget(self.limit)
        f.addStretch()
        self.warning=label('','status');self.warning.setWordWrap(True)
        side.addWidget(self.warning)
        self.check_button=button('检查设备',self.check_site,'check','chip',BLUE)
        side.addWidget(self.check_button)
        self.joint_button=button('开始联合实验  ·  MATLAB',self.start_joint,'check','pulse',BLUE)
        self.joint_button.setToolTip('先在 MATLAB 测速采集中点击「等待联合实验」。预检并确认后，先采集再自动运动。')
        side.addWidget(self.joint_button)
        actions=box()
        self.go=button('',self.start,'primary','play','white')
        self.halt=button('请求停止',self.cancel,'stop','stop','white');self.halt.setEnabled(False)
        actions.addWidget(self.go,3);actions.addWidget(self.halt,2);side.addLayout(actions)

    def setup_plan(self,right):
        self.plan_panel=QFrame();self.plan_panel.setObjectName('card')
        right.addWidget(self.plan_panel,1)
        layout=box(self.plan_panel,True,20,12)
        title=box();title.addWidget(badge('path'))
        title.addWidget(label('本次运动计划','heading'));title.addStretch()
        self.plan_tag=label('相对位移  ·  尚未启动','pill')
        title.addWidget(self.plan_tag)
        layout.addLayout(title)
        values=box()
        self.plan_values=[]
        self.plan_labels=[]
        self.plan_units=[]
        for text,unit in [('目标位移','mm'),('设定速度','mm/s'),('预计用时','s')]:
            col=box(vertical=True,gap=4)
            self.plan_labels.append(label(text,'muted'))
            col.addWidget(self.plan_labels[-1])
            number=box(gap=6)
            reading=NumberLabel('—');reading.setObjectName('value')
            reading.setMinimumWidth(24)
            self.plan_values.append(reading)
            self.plan_units.append(label(unit,'note'))
            number.addWidget(reading);number.addWidget(self.plan_units[-1],0,Qt.AlignBottom)
            number.addStretch();col.addLayout(number)
            values.addLayout(col,1)
        layout.addSpacing(2)
        layout.addLayout(values)
        self.plan=TravelPlan();layout.addWidget(self.plan,1)
        self.plan.marker_changed.connect(self.invalidate_marker)
        self.plan.reverse_requested.connect(lambda: self.dirgroup.button(1-self.dirgroup.checkedId()).click())
        details=box()
        details.addWidget(badge('pulse'))
        self.plan_detail=label('','note');self.plan_detail.setWordWrap(True)
        details.addWidget(self.plan_detail,1)
        layout.addLayout(details)
        self.plan_note=label('','muted')
        self.plan_note.setWordWrap(True)
        layout.addWidget(self.plan_note)

    def toggle_advanced(self):
        expanded=self.advanced.isChecked()
        ring=self.stop_by!='segment'
        self.strategy_row.setVisible(expanded and ring)
        self.lines[3][0].setVisible(expanded)
        self.lines[4][0].setVisible(expanded and self.mode=='control')
        detail=self.strategy.currentText() if ring else '脉冲系数'
        if not ring and self.mode=='control':
            detail+=' / 提前停车'
        self.advanced.setText(('收起参数  ▴' if expanded else '更多参数  ▾') + '    ·    '+detail)

    def open_records(self):
        try:
            ROOT.mkdir(parents=True,exist_ok=True)
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(ROOT))):
                raise OSError(str(ROOT))
        except OSError as exc:
            QMessageBox.warning(self,'无法打开记录目录',str(exc))

    def open_network(self):
        if self.running:return
        self.checked=None
        self.adopt.hide()
        self.suggested_hz=None
        self.sync_actions()
        dialog=NetworkDialog(self,self.network)
        dialog.exec()
        if dialog.changed:self.plan.clear_marker()
        self.network_button.setText('导轨网络 · 临时' if self.network.temporary else '导轨网络')
        if self.link_state=='停机状态待核实':
            dialog.deleteLater()
            return
        if dialog.changed:
            self.last_read=None
            if dialog.reading:
                self.last_read=(dialog.reading['pc_time'][11:19],dialog.reading['read_ms'])
            self.set_link('网络已验证' if dialog.reading else '尚未检查',MUTED)
        self.message.setStyleSheet('')
        self.message.setText('请核对网卡和现场位置，运动前重新检查设备。')
        dialog.deleteLater()

    def open_diagnostic(self):
        if self.running:return
        self.checked=None
        self.sync_actions()
        dialog=DiagnosticDialog(self)
        dialog.exec()
        if dialog.items:
            for r in dialog.items:
                if not r['error']:
                    self.last_read=(r['time'][11:19],r['read_ms'])
            failed=any(r['status']!='正常' for r in dialog.items)
            self.set_link('诊断有异常' if failed else '诊断已结束',AMBER if failed else MUTED)
        self.message.setStyleSheet('')
        self.message.setText('通信诊断已关闭。发起运动前请重新检查设备。')
        dialog.deleteLater()

    def open_speeds(self):
        if self.running:return
        try:k=check_k(float(self.inputs[3].text()))
        except (ValueError,OverflowError):
            QMessageBox.warning(self,'系数无效','请先核对主界面脉冲系数。');return
        self.checked=None
        self.sync_actions()
        dialog=SpeedDialog(self,k,self.active.warning)
        dialog.exec()
        dialog.deleteLater()
        if self.mode=='control':
            self.message.setStyleSheet('')
            self.message.setText('设备速度设置已关闭。发起实机运动前请重新检查设备。')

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
        self.sync_actions()
        dialog=CalibrationDialog(self,self.store,k)
        accepted=dialog.exec()
        if dialog.last_read or dialog.site_error:
            self.plan.clear_marker()
            self.refresh()
        if dialog.last_read:
            self.last_read=dialog.last_read
            self.set_link('校准读取已结束',MUTED)
        if dialog.site_error:
            self.set_link('校准任务异常','#b52d3a')
        if accepted:self.reload_calibration()
        elif self.mode=='control':
            self.message.setStyleSheet('')
            self.message.setText('校准窗口已关闭。发起运动前请重新检查设备。')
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
        if mode not in ('control','monitor','profile'):raise ValueError(mode)
        if mode!='control':self.save_motion()
        self.mode=mode
        self.checked=None
        for key,widget in self.nav.items():
            widget.setChecked(key==mode)
        self.tools.setText('离线梯形规划  ▾' if mode=='profile' else '更多工具  ▾')
        self.title.setText(dict(control='单段运动',monitor='只读监测',profile='梯形规划')[mode])
        self.preset.model().item(self.preset.count()-1).setEnabled(mode!='profile')
        self.folder=None;self.export.setEnabled(False);self.report.setEnabled(False)
        self.monitor_hint.setVisible(mode=='monitor')
        self.profile=mode=='profile'
        for w in (*self.motion_widgets,self.preset):
            w.setVisible(mode!='monitor')
        self.lines[5][0].setVisible(self.profile)
        self.limit.setText(f'单段 ≤ {MAX_SEGMENT_MM:,} mm   ·   速度 ≤ {MAX_MM_S/1000:g} m/s   ·   1–120 s' if mode=='control' else
                           '规划峰速 ≤ 3 m/s' if self.profile else '')
        self.limit.setVisible(mode!='monitor')
        self.go.setVisible(not self.profile)
        self.go.setText('开始监测' if mode=='monitor' else '确认实机运动')
        self.halt.setText('结束记录' if mode=='monitor' else '请求停止')
        self.halt.setVisible(not self.profile)
        self.check_button.setVisible(mode=='control')
        self.joint_button.setVisible(mode=='control')
        self.network_button.setVisible(not self.profile)
        self.diagnostic.setVisible(not self.profile)
        self.warning.setText(dict(profile='仅计算梯形规划，输入的是平均速度。',
                                  monitor='只读记录，结束监测不会停止电机。',
                                  control='须有人值守并能独立停车。断线可能持续运动，软件停止不能替代现场急停。')[mode])
        self.warning.setStyleSheet('color:#a43227' if mode=='control' else 'color:#56708d')
        self.message.setStyleSheet('')
        self.message.setText(dict(control='设置方向、距离和速度，再点「检查设备」。检查只读，不会启动导轨。',
                                  monitor='点击「开始监测」读取现场数据。运动控制已自带记录，无需另开监测。',
                                  profile='调整参数即可查看计算结果，不采集设备数据，不生成实验报告。')[mode])
        self.rows.clear()
        self.set_link(self.link_state,self.link_color)
        self.refresh()

    def set_link(self,state,color):
        self.link_state,self.link_color=state,color
        offline=self.profile
        self.link.setText('离线工具' if offline else state)
        self.link.setStyleSheet('color:'+ (BLUE if offline else color))
        if offline:
            self.read_info.setText('仅计算规划参数，不连接 PLC。')
        elif self.last_read:
            stamp,ms=self.last_read
            self.read_info.setText(f'最近完整读取  {stamp}    ·    {ms:.1f} ms / 轮')
        elif state=='尚未检查':
            self.read_info.setText('按需连接 PLC，启动软件不会操作设备。')
        else:
            self.read_info.setText('本次会话尚未收到完整的 PLC 数据。')

    def sync_actions(self):
        if self.running:return
        ready=self.valid
        if self.mode=='control':
            seconds=0 if self.checked is None else ceil(120-(time.monotonic()-self.checked))
            if self.checked is not None and seconds<=0:
                self.checked=None
                self.message.setStyleSheet('')
                self.message.setText('预检已过期，请重新检查设备。')
            ready=ready and seconds>0 and not bool(self.active.warning)
            self.check_button.setText(f'预检通过  ·  {seconds} s 内有效  /  重新检查' if seconds>0 else '检查设备  ·  只读预检')
            self.check_button.setEnabled(self.valid)
            if self.map_zones:
                if seconds>0:
                    values=' / '.join(f'{v:,}' for v in self.checked_zones)
                    self.plan_note.setText(f'预检原值 D502 / D504 / D510 / D512    ·    {values} Hz')
                else:
                    self.plan_note.setText('确认运动后临时设置四区，停稳后逐项核对并恢复。无需配套双速 PLC。')
            elif self.two_speed:
                gear='直线' if WallRail.on_straight(self.plan.marker) and not self.checked_inputs else '弯道'
                self.plan_note.setText('需 RailStart v2。未标记或传感器触发时用弯道档。' if seconds<=0 else
                                       f'起步已选{gear}档，请核对位置和减速余量。')
            elif self.stop_by!='segment':
                self.plan_note.setText('确认后临时设置弯后速度，停稳后恢复。弯道与 A/B 区保持原值。' if seconds<=0 else
                    f'弯后 D504  {self.checked_zones[1]:,} → {self.running_task.hz:,} Hz    ·    弯道、A/B 区保持原值')
            else:
                self.plan_note.setText('本次可确认一次运动。请核对方向、行程和制停余量。' if seconds>0 else
                                       '以当前停稳位置为起点。方向按 PLC 定义，图中距离为沿轨行程。')
        self.go.setEnabled(ready)
        self.joint_button.setEnabled(self.mode=='control' and ready)

    @property
    def stop_by(self):
        if self.mode!='control':return 'segment'
        return ('segment','distance','time')[self.route.currentIndex()]

    @property
    def two_speed(self):
        return self.stop_by!='segment' and self.strategy.currentText()!=FOUR_ZONE

    @property
    def map_zones(self):
        return self.two_speed and self.strategy.currentText()==MAPPED

    def invalidate_marker(self):
        if self.checked is not None and self.strategy.currentText()==SELECTOR and self.two_speed:
            self.checked=None
            self.message.setText('起点标记已改变，请重新预检。')
            self.sync_actions()

    def change_route(self):
        self.checked=None
        self.message.setStyleSheet('')
        self.message.setText('原厂 PLC 使用 D502 作为弯道速度，D504、D510、D512 统一为直线速度。' if self.map_zones else
                             '按实际位置标记靠墙平台。未标记、靠近传感器或已有输入触发时，以弯道档起步。' if self.two_speed else
                             '环形从弯道速度起步，PLC 出弯后切换到指定速度。预检只读，确认实机运动后才会写入。'
                             if self.stop_by!='segment' else '单段模式不跨变速点，距离或时间先到即请求停车。')
        self.refresh()

    def adopt_straight(self):
        if self.running or self.stop_by=='segment' or not self.suggested_hz:return
        hz=self.suggested_hz
        try:
            k=check_k(float(self.inputs[3].text()))
        except ValueError:
            return
        self.inputs[2].setText(f'{hz/k/SPEED[self.old_units[1]]:.15g}')
        self.refresh()
        self.message.setStyleSheet('')
        self.message.setText('已按上次 D504 填写弯后速度。请核对参数后重新检查设备。')

    def load_curve_preset(self):
        if self.running or not self.two_speed or self.stop_by!='time':return
        self.checked=None
        self.units[1].setCurrentText('mm/s')
        self.inputs[2].setText('40')
        self.curve_speed.setText('10')
        self.refresh()
        self.message.setStyleSheet('')
        self.message.setText('低速对照仅填写两档速度。请核对方向和时长，计时从启动开始。原有停车保护仍生效。')

    def input_index(self):
        if self.stop_by=='distance':return 1
        if self.stop_by=='time':return 0
        return (2,1,0)[self.pair.currentIndex()]

    def load(self,i):
        if not i:return
        # The speed stays editable after a preset is selected.
        self.pair.setCurrentIndex(1)
        self.time_unit.setCurrentIndex(0)
        for u in self.units:u.setCurrentIndex(0)
        d,t=self.preset.currentText().split(' / ')
        self.inputs[0].setText(d.split()[0])
        self.inputs[2].setText(f'{float(d.split()[0])/float(t.split()[0]):g}')
        self.preset.setCurrentIndex(0);self.refresh()

    def convert(self):
        now=self.time_unit.currentText()
        if self.old_time!=now:
            try:self.inputs[1].setText(f'{float(self.inputs[1].text())*TIME[self.old_time]/TIME[now]:.15g}')
            except ValueError:self.inputs[1].clear()
            self.old_time=now
        new=tuple(u.currentText() for u in self.units)
        for i,idx,units in [(0,0,DISTANCE),(1,2,SPEED)]:
            if self.old_units[i]!=new[i]:
                try:self.inputs[idx].setText(f'{float(self.inputs[idx].text())*units[self.old_units[i]]/units[new[i]]:.12g}')
                except ValueError:self.inputs[idx].clear()
        self.old_units=new;self.refresh()

    def task(self):
        v=[w.text() for w in self.inputs]
        k=float(v[3])
        if self.mode=='monitor':return Task(100,5,k)
        idx=self.input_index()
        m=solve(PAIRS[2-idx],*v[:3],*self.old_units,self.dirgroup.checkedId()==1,self.old_time)
        vals=(abs(m.mm)/DISTANCE[self.old_units[0]],m.seconds/TIME[self.old_time],m.speed/SPEED[self.old_units[1]])
        self.inputs[idx].setText(f'{vals[idx]:.15g}')
        if self.profile:
            if not 1<=m.seconds<=120 or not 45<=k<=60:raise ValueError('规划时间 1–120 s，系数 45–60 pulse/mm')
            return Move(m.mm,m.seconds,float(v[5]),3000,1e9,k)
        curve=float(self.curve_speed.text()) if self.two_speed else None
        return Task(m.mm,m.seconds,k,float(v[4]),self.stop_by,curve_speed=curve,map_zones=self.map_zones)

    def refresh(self,*_):
        if self.running:return
        self.adopt.hide()
        self.suggested_hz=None
        try:temporary=float(self.inputs[3].text())!=self.active.k
        except ValueError:temporary=True
        status='手动输入 · 仅本次有效' if temporary else self.active.label
        self.cal_status.setText(self.active.warning or f'{self.inputs[3].text()} pulse/mm    ·    {status}')
        self.cal_status.setStyleSheet('color:#ba2939' if self.active.warning else '')
        idx=self.input_index()
        ring=self.stop_by!='segment'
        self.toggle_advanced()
        self.curve_row.setVisible(self.two_speed)
        self.curve_preset.setVisible(self.two_speed and self.stop_by=='time')
        self.dir_label.setText('靠墙平台' if ring else '运动方向')
        self.dirgroup.button(0).setText('←  正向' if ring else '正向  →')
        self.dirgroup.button(1).setText('反向  →' if ring else '←  反向')
        if ring and self.checked is not None:
            self.checked=None
            self.message.setText('环形参数已改变，请重新检查设备。')
        self.route_row.setVisible(self.mode=='control')
        self.pair_row.setVisible(not ring and self.mode!='monitor')
        self.preset.setVisible(not ring and self.mode!='monitor')
        if self.mode=='control':
            self.title.setText('环形运行' if ring else '单段运动')
            self.limit.setText(f'直线 ≤ 3 m/s    ·    弯道 ≤ {200 if self.map_zones else 100} mm/s' if self.two_speed else
                               '分区按 PLC 设置，按指定条件停车。' if ring else
                               f'单段 ≤ {MAX_SEGMENT_MM:,} mm   ·   速度 ≤ {MAX_MM_S/1000:g} m/s   ·   1–120 s')
        self.plan_tag.setText('原厂双速  ·  尚未启动' if self.map_zones else
                              'PLC 起点选档  ·  尚未启动' if self.two_speed else
                              '原厂四区  ·  尚未启动' if ring else '相对位移  ·  尚未启动')
        self.plan_labels[0].setText('实际路程' if self.stop_by=='time' else '目标行程' if ring else '目标位移')
        self.plan_labels[1].setText('直线速度' if self.two_speed else '弯后速度' if ring else '设定速度')
        self.plan_labels[2].setText('目标时长' if self.stop_by=='time' else '实际用时' if ring else '预计用时')
        self.plan_units[2].setText(self.old_time if self.stop_by=='time' else 's')
        if self.profile:
            self.plan_tag.setText('梯形规划  ·  仅计算')
            self.plan_labels[1].setText('峰值速率')
            self.plan_note.setText('起止速度均为零，加速和减速时间相同。图中为规划速率。')
        for i,n in enumerate(['运动距离','运动时间','平均速度' if self.profile else '运动速度']):
            self.lines[i][0].setVisible(self.mode!='monitor' and not (ring and idx==i))
            if ring and i==2:n='直线速度' if self.two_speed else '弯后速度'
            self.lines[i][1].setText(n if idx!=i else ('距离','时间','速度')[i]+' (自动)')
            self.inputs[i].setReadOnly(idx==i)
        if self.mode!='monitor':
            self.inputs[idx].clear()
        self.rows.clear()
        self.folder=None;self.export.setEnabled(False);self.report.setEnabled(False)
        self.valid=False
        plan_task=None
        self.plan_detail.setText('参数无效，不能启动')
        for w in self.plan_values:w.setText('—')
        try:
            a=self.task();self.k=a.k
            if self.profile:
                plan_task=a
                for w,value in zip(self.plan_values,(a.distance,abs(a.peak),a.duration)):
                    w.setText(f'{value:.6g}')
                self.plan_detail.setText(a.summary())
                text=f'加速度   {a.accel:.5g} mm/s²\n目标脉冲   {a.pulses:+,}'
            elif self.mode=='monitor':
                text='距离按当前脉冲系数估算。\nD100 可能在自动启动时清零。'
            elif self.mode=='control':
                plan_task=a
                for w,value in zip(self.plan_values,(f'{a.mm:+.6g}',f'{a.speed:.5g}',f'{a.seconds:.5g}')):
                    w.setText(value)
                self.plan_detail.setText(f'目标脉冲   {a.sign*a.target:+,}     ·     启动频率   {a.hz:,} Hz     ·     提前停车   {a.lead:g} s')
                text=(f'本段  {a.speed/1000:.5g} m/s    ·    每 {PERIOD*1000:g} ms 约 {a.speed*PERIOD:.1f} mm\n'
                      '请核实直线行程、制停余量及设备侧保护。') if a.project_run else ''
                if ring:
                    self.plan_values[0].setText('—' if idx==0 else f'{abs(a.mm):.7g}')
                    self.plan_values[2].setText('—' if idx==1 else f'{a.seconds/TIME[self.old_time]:.7g}')
                    goal=f'目标 {a.target:,} 脉冲' if idx==1 else f'计时 {a.seconds:g} s'
                    self.plan_detail.setText(f'{goal}    ·    弯后 {a.hz:,} Hz    ·    提前停车 {a.lead:g} s')
                    sensor='X6' if a.sign>0 else 'X5'
                    text=f'按弯道速度起步，经过出弯点 {sensor} 后才使用弯后速度。'
                    if a.two_speed:
                        entry,exit=('S1','S4') if a.sign>0 else ('S4','S1')
                        self.plan_detail.setText(f'{goal}    ·    直线 {a.hz:,} Hz    ·    弯道 {a.curve_hz:,} Hz')
                        if a.map_zones:
                            text=f'起步按弯道档 {a.curve_hz/a.k:.2f} mm/s。{exit}、S2、S3 切直线速度，{entry} 切回弯道速度。'
                            self.plan_detail.setText(f'{goal}   ·   D502  {a.curve_hz:,} Hz   ·   D504 / D510 / D512  {a.hz:,} Hz')
                        else:
                            text=f'标记直线可申请直线档。{entry} 入弯减速，{exit}、S2、S3 切直线档。'
                    if idx==0:text+='计时从启动开始。'
            self.summary.setStyleSheet('')
            self.valid=True
        except (ValueError,OverflowError) as exc:
            text=str(exc) if not isinstance(exc,OverflowError) else '参数超出范围'
            if 'float' in text:text='请输入完整的数值'
            self.summary.setStyleSheet('color:#a6301c;background:#fff0e9')
        self.summary.setText(text)
        self.summary.setVisible(bool(text))
        if not ring or self.mode!='control':
            self.plan.clear_marker()
        self.plan.set_task(plan_task)
        self.show_plan(self.mode!='monitor')
        self.sync_actions()
        self.display()

    def show_plan(self,visible):
        self.plan_panel.setVisible(visible)
        self.graphs.setVisible(not visible)
        self.plan.update()

    def append(self,row):
        if 'sample_id' not in row:enrich(row,self.rows[-1] if self.rows else None,self.k,PERIOD)
        self.rows.append(row)

    def redraw(self,*_):
        end=self.rows[-1]['t_s'] if self.rows else 0
        window=[10,30,60][self.period.currentIndex()]
        left=max(0,end-window)
        self.bounds=(left,max(end,left+1) if self.rows else window)
        self.visible=[r for r in self.rows if r['t_s']>=left]
        for chart in self.charts:chart.update()

    def display(self):
        row=self.rows[-1] if self.rows else {}
        for w,k in zip(self.metrics,('path_mm','segment_mm','position_mm','D1200','auto_cmd')):
            v=row.get(k)
            w.setText('—' if v is None else f'{v:.2f}' if abs(v)<100000 else f'{v:.5g}')
        for i,(w,txt) in enumerate(self.bits):
            if self.two_speed and i>=3:
                txt=('S3  X3','S2  X4','S1  X5','S4  X6')[i-3]
                inner='直线速度'
                roles=(inner,inner,'入弯','出弯') if self.dirgroup.checkedId()==0 else (inner,inner,'出弯','入弯')
                w.setToolTip(txt+' · '+roles[i-3])
            else:
                w.setToolTip(SENSORS[i])
            v=row.get(f'X{i}')
            fg,bg=('#bd3446','#fff0ef') if v and i in (1,2) else ('#007d68','#daf7ef') if v else ('#697b92','#f0f4f9')
            w.setText(('—  ' if v is None else '●  ' if v else '○  ')+txt)
            w.setStyleSheet(f'background:{bg};color:{fg};padding:5px 1px;border-radius:6px;font-size:12px')
        if row:
            stamp=row['pc_time'][11:19]
            self.raw.setText(f"{stamp}    ·    D100  {row['D100']:,}    ·    M21  {row['M21']}    ·    #{row['sample_id']}    ·    {row['t_s']:.3f} s")
            self.raw.setToolTip('   '.join(f'{k} = {row[k]}' for k in ('D502','M500','SM460','D506','read_ms') if k in row))
            self.source.setText(row['pc_time'][11:23])
        else:
            self.raw.setText('尚无采样');self.raw.setToolTip('');self.source.setText('等待数据')
        self.redraw()

    def check_site(self):
        if not self.running and self.mode=='control':
            self.launch('check')

    def start(self):
        if not self.running and not self.profile:
            self.launch(self.mode)

    def start_joint(self):
        if self.running or self.mode!='control':return
        try:
            joint=find_ready()
        except (OSError, ValueError, KeyError, TypeError, JointError) as exc:
            QMessageBox.warning(self,'未能连接 MATLAB 采集会话',str(exc));return
        self.launch('control',joint=joint)

    def launch(self,mode,*,joint=None):
        try:a=self.task()
        except (ValueError,OverflowError) as exc:
            QMessageBox.warning(self,'参数无效',str(exc));return
        if mode=='control':
            if self.active.warning:
                QMessageBox.warning(self,'请确认校准配置',self.active.warning);return
            if self.checked is None or time.monotonic()-self.checked>120:
                QMessageBox.warning(self,'尚未预检','请先点击「检查设备」，通过后两分钟内可启动一次。');return
            a=replace(a,start_inputs=self.checked_inputs)
            direction='反向' if a.mm<0 else '正向'
            if a.ring:
                if not self.checked_zones:return
                section=WallRail.describe(self.plan.marker,a)[0] if self.plan.marker is not None else None
                straight=a.uses_selector and WallRail.on_straight(self.plan.marker)
                try:a=replace(a,zones=self.checked_zones,marked_section=section,marked_straight=straight,
                              checked_position=self.checked_position if a.uses_selector else None)
                except (ValueError,RuntimeError) as exc:
                    QMessageBox.warning(self,'分区核对失败',str(exc));return
                target=(f'累计 {abs(a.mm):g} mm' if a.stop_by=='distance' else
                        f'运行 {a.seconds/TIME[self.old_time]:g} {self.old_time}（{a.seconds:g} s）')
                description=(f'环形运行，{target}停车，提前 {a.lead:g} s。\n'
                             '设置方向 M500 并触发 M11、M12。')
                if a.map_zones:
                    description=(f'原厂双速 · 四区映射，{target}停车，提前 {a.lead:g} s。\n'
                                 '临时设置四区与方向，逐项回读后触发启停。')
                elif a.uses_selector:
                    description=(f'PLC 起点选档，{target}停车，提前 {a.lead:g} s。\n'
                                 '提交一次性任务号、起步档和心跳，临时设置方向。四区原值保持不变。')
                start_hz=a.hz if a.start_gear==2 else a.curve_hz if a.two_speed else a.zones[0]
                description+=f'\n手动起点 {section or "未标记"}{"（仅记录）" if not a.uses_selector else ""}。'
                description+=f'按{"直线" if a.start_gear==2 else "弯道"}档 {start_hz/a.k:.2f} mm/s（{start_hz:,} Hz）起步。'
                if a.start_gear==2:
                    description+='\n将立即使用直线指令。请目视确认平台位于直线，两台平台均有足够入弯减速距离。'
            else:
                description=(f'{abs(a.mm):g} mm    ·    {a.seconds:g} s\n'
                             f'速度 {a.speed:g} mm/s（{a.speed/1000:g} m/s），频率 {a.hz} Hz，目标 {a.sign*a.target:+,} 脉冲。\n'
                             f'系数 {a.k:.6f} pulse/mm。会临时写 D502、M500 并触发 M11、M12。')
            prompt=(f'{IP}  /  站号 1    ·    {direction}  {description}\n{a.input_notice()}{a.confirmation()}'
                    '请核实设备、方向、行程与制停余量。确认有人能独立停车，触摸屏及其他控制端无人同时操作。\n'
                    '断线可能持续运动。确定下发本次实机命令？')
            if joint is not None:
                prompt=joint.describe(a.seconds)+prompt
            if QMessageBox.warning(self,'实机运动确认',prompt,QMessageBox.Yes|QMessageBox.No,QMessageBox.No)!=QMessageBox.Yes:return
            if self.checked is None or time.monotonic()-self.checked>120:
                self.message.setText('预检已过期，请重新检查。');return
        checked_at,check_folder=self.checked,self.check_folder
        self.checked=None;self.running=True;self.job=mode;self.stop.clear();self.k=a.k
        if mode=='control':self.plan.clear_marker()
        self.adopt.hide()
        self.running_task=a
        self.slow_poll=False
        self.issue=''
        self.folder=None;self.rows.clear();self.display()
        self.show_plan(mode=='check')
        for w in self.locked_widgets():w.setEnabled(False)
        self.halt.setEnabled(mode!='check')
        self.message.setStyleSheet('')
        self.message.setText('正在只读预检。通信超时最多重试三次，须连续两轮通过。' if mode=='check' else '准备中…')
        self.set_link('正在连接',BLUE)
        if joint is not None:
            self.set_link('等待示波器',BLUE)
            self.message.setText('正在向 MATLAB 请求采集。点击「请求停止」可取消等待。')
        self.check_button.setText('正在预检…' if mode=='check' else '单次任务执行中')
        def run():
            try:
                if joint is None:
                    result=trial(mode,a,self.stop,self.queue.put)
                else:
                    result=trial(mode,a,self.stop,self.queue.put,joint=joint,checked_at=checked_at)
            except JointError as exc:
                result=None,dict(error=str(exc))
            except LinkError as exc:
                result=None,dict(error=str(exc),link_error=exc.kind)
            except Exception as exc:
                text=f'任务或记录保存失败 · {exc}'
                if mode=='control':text+='。请立即核实现场停机及参数。'
                result=None,dict(error=text)
            folder,detail=result
            if joint is not None and joint.accepted is None:
                try:joint.cancel_wait()
                except OSError as exc:
                    detail['error']+=f' · 未能通知 MATLAB 取消，请检查采集端：{exc}'
            self.queue.put(result)
            if joint is not None and folder:
                # The controller lock and socket are released. Do not delay the stop result.
                try:
                    dest=joint.archive(check_folder,folder,detail)
                    text=f'联合日志已校验并归档至 {dest.parent.name}/rail_logs'
                except Exception as exc:
                    text=f'联合日志未归档：{exc} 原件保留在 {folder.name}。'
                self.queue.put(dict(archive=text, folder=folder))
        Thread(target=run,daemon=False).start()

    def locked_widgets(self):
        return (*self.nav.values(),self.tools,self.calibrate,self.form,self.plan,self.preset,self.network_button,self.diagnostic,
                self.export,self.report,self.check_button,self.go,self.joint_button)

    def cancel(self):
        self.stop.set()
        self.halt.setEnabled(False)
        if self.job=='reset':
            self.message.setText('请等待复位核验结束后再关闭。')
            return
        self.message.setText('正在保存，不会停止电机。' if self.job=='monitor' else '已请求停止，请确认现场状态。')

    def complete(self,folder,info):
        mode=self.job
        self.job=None
        self.running=False
        if mode=='control':self.save_motion()
        self.folder=folder
        for w in self.locked_widgets():w.setEnabled(True)
        self.halt.setEnabled(False)
        self.report.setEnabled(bool(folder and (folder/'index.html').exists()))
        self.export.setEnabled(bool(folder and self.rows and (folder/'samples.csv').is_file()))
        error=info.get('error','')
        if mode=='reset':
            self.set_link('复位未确认' if error else 'PLC 已就绪','#b52d3a' if error else TEAL)
            self.message.setStyleSheet('color:#ba2939;font-weight:bold' if error else '')
            self.message.setText(error or '手动复位成功，旧请求已清空。请核对方向、四区和起点，再点击「检查设备」。')
            self.sync_actions()
            return
        if mode=='control' and info.get('commands') and not info.get('stop_confirmed'):
            self.set_link('停机状态待核实','#b52d3a')
        elif info.get('link_error'):
            self.set_link(info['link_error'],'#b52d3a')
        elif not self.rows:
            self.set_link('本次无完整数据',MUTED)
        elif self.slow_poll:
            self.set_link('读取曾超限','#b05015')
        else:
            self.set_link('PLC 已响应 · 读取已结束','#007763')
        if error:
            text=error
            if info.get('commands') and not info.get('stop_confirmed'):
                text+=' 请立即现场确认停机及参数。'
            if mode=='check':
                text='预检未通过 · '+text
        elif mode=='check':
            if not self.stop.is_set() and self.rows and 'checked_at' in info:
                self.checked_zones=tuple(self.rows[-1][key] for key in ZONE_KEYS)
                self.checked_inputs=info['checked_inputs']
                self.checked_position=self.rows[-1]['D100']
                self.checked=info['checked_at']
                self.check_folder=folder
                hz=self.checked_zones[1]
                if self.running_task.ring and not self.running_task.two_speed and MIN_HZ<=hz<=max_command_hz(self.k) and hz!=self.running_task.hz:
                    self.suggested_hz=hz
                    self.adopt.setText(f'改用原弯后速度  {hz/self.k:.3f} mm/s')
                    self.adopt.show()
                count=len(info.get('retries',[]))
                if count:self.set_link(f'通信重试 {count} 次后恢复','#a45213')
                text=(f'通信重试 {count} 次后，两轮预检通过。此前通信有异常，请先排查。' if count else
                      '预检通过。请复核运动计划。只读检查未测试写入或实际停车能力。')
                text=self.running_task.zone_notice(self.checked_zones)+text
            else:
                text='预检未完成，请重新检查。'
        elif mode=='monitor':
            text='只读监测结束。停止记录不会停止电机。'
        else:
            v=info['result']
            diff=f"时间偏差 {v['time_error_s']:+.3f} s" if v['error_mm'] is None else f"估算偏差 {v['error_mm']:+.2f} mm"
            text=f"已确认静止   ·   估算位移 {v['position_mm']:.2f} mm   ·   脉冲窗口 {v['pulse_window_s']:.3f} s   ·   {diff}"
            if info.get('mapping_restored'):text+='   ·   四区与方向已恢复'
            elif info.get('d504_restored'):text+='   ·   D504 已恢复'
            text+="\n"+speed_summary(v)
        if info.get('curve_trace') and info.get('stop_confirmed'):
            text+='\n'+info['curve_trace']['summary']
        if folder and info.get('joint_session'):
            text+='\n正在关联 MATLAB 采集目录并归档日志。'
        self.message.setStyleSheet('color:#ba2939;font-weight:bold' if error else '')
        self.message.setText(text)
        self.sync_actions()
        if (mode=='check' and error and not self.stop.is_set() and self.rows
                and self.rows[-1].get('track_state')==FAULT):
            self.recovery_dialog(self.rows[-1])

    def recovery_dialog(self,row):
        request=row['track_request']
        box=QMessageBox(self)
        box.setWindowTitle('起点选档 · 故障处理')
        box.setIcon(QMessageBox.Warning)
        box.setText(fault_message(row))
        detail=f"{IP}  ·  站号 1  ·  任务号 {request[5]}，心跳 {request[6]}，启动字 {request[8]}。\n\n"
        reset=None
        if row['track_fault'] in RESET_FAULTS:
            detail+=("手动复位会写入并释放维护位 M1515，清除旧请求。不会启动或续跑。\n"
                     "请先排查故障，确认现场符合下列条件。重新检查只读，不执行复位。")
            attest=QCheckBox('我已确认导轨停稳、伺服动力已隔离、其他控制端已停止写入')
            box.setCheckBox(attest)
            reset=box.addButton('手动复位',QMessageBox.ActionRole)
            reset.setEnabled(False)
            attest.toggled.connect(reset.setEnabled)
        else:
            detail+='请独立确认停车、隔离动力并排除故障，由现场维护人员处理后再重新检查。'
        box.setInformativeText(detail)
        retry=box.addButton('重新检查（只读）',QMessageBox.AcceptRole)
        cancel=box.addButton('返回',QMessageBox.RejectRole)
        box.setDefaultButton(cancel)
        box.exec()
        if box.clickedButton() is retry:self.check_site()
        elif reset is not None and box.clickedButton() is reset and attest.isChecked():
            self.reset_fault(row)

    def reset_fault(self,row):
        if self.running:return
        self.checked=None
        self.check_folder=None
        self.running=True
        self.job='reset'
        self.stop.clear()
        self.plan.clear_marker()
        for widget in self.locked_widgets():widget.setEnabled(False)
        self.set_link('维护复位中',BLUE)
        self.message.setStyleSheet('')
        self.message.setText('正在复核静止、联锁和故障任务，随后执行维护复位。不会启动导轨。')
        folder=self.folder
        def run():
            error=''
            try:
                with single_writer(ROOT):
                    plc=connect()
                    try:reset_selector_fault(plc,row,self.stop)
                    finally:plc.s.close()
            except Exception as exc:
                error=str(exc) or type(exc).__name__
            self.queue.put((folder,dict(error=error)))
        Thread(target=run,daemon=False).start()

    def poll(self):
        dirty=False
        while not self.queue.empty():
            item=self.queue.get()
            if isinstance(item,tuple):
                self.complete(*item)
            elif 'joint' in item:
                if not self.stop.is_set():self.message.setText(item['joint'])
            elif 'archive' in item:
                if self.folder==item['folder'] and not self.running:
                    text=self.message.text().removesuffix('\n正在关联 MATLAB 采集目录并归档日志。')
                    self.message.setText(text+'\n'+item['archive'])
                self.joint_button.setToolTip(item['archive'])
            elif 'issue' in item:
                self.issue=item['issue']
                self.message.setStyleSheet('color:#ba2939;font-weight:bold')
                self.message.setText(self.issue)
                self.set_link('任务中断','#b52d3a')
            else:
                self.append(item);dirty=True
                self.last_read=(item['pc_time'][11:19],item['read_ms'])
                self.slow_poll |= item['read_ms']>read_limit_ms(item)
        if dirty:
            if self.running and not self.stop.is_set() and not self.issue:
                r=self.rows[-1]
                if r['read_ms']>read_limit_ms(r):
                    self.set_link('读取超限','#b05015')
                else:
                    self.set_link('PLC 读取中',TEAL)
                self.message.setText(f"{r.get('phase','采集')}   ·   {r['pc_time']}    /    {r['read_ms']:.1f} ms 每轮    /    距离按脉冲估算")
                if r.get('phase')=='运动' and self.running_task.ring:
                    task=self.running_task
                    if task.stop_by=='time':
                        elapsed=r.get('motion_s',0)
                        status=f"已运行 {elapsed:.1f} s    ·    剩余约 {max(0, task.seconds-elapsed):.1f} s"
                    else:
                        status=f"目标 {abs(task.mm):g} mm    ·    已走约 {abs(r['D100'])/task.k:.1f} mm"
                    if task.uses_selector:
                        status+=f"    ·    {r['track_phase']}    {TRACK_SENSORS[r['track_sensor']]}"
                    self.message.setText(f"{status}    ·    当前指令 {r['D506']/task.k:+.2f} mm/s    ·    读取 {r['read_ms']:.1f} ms")
            self.display()
        if self.checked is not None:self.sync_actions()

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
        else:
            try:self.network.restore()
            except (RuntimeError,OSError) as exc:
                QMessageBox.warning(self,'临时地址尚未确认移除',str(exc))
                if self.network.temporary:
                    e.ignore()
                    return
            self.save_motion()
            e.accept()


if __name__=='__main__':
    application=QApplication(sys.argv)
    application.setStyle('Fusion')
    screen=Studio()
    screen.show()
    sys.exit(application.exec())

