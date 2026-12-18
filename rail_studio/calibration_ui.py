"""Qt workflow for measuring, verifying and restoring the pulse scale."""
import math
import time
from queue import SimpleQueue
from threading import Event, Thread
from uuid import uuid4

from PySide6.QtCore import Qt, QTimer, QRectF, QPointF
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QFileDialog, QFrame,
    QHeaderView, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton,
    QScrollArea, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from rail_studio.calibration import NOMINAL, DEMO, MANUAL, WATCH, CONTROL, Sample, Result
from rail_studio.calibration_capture import Counts, capture
from rail_studio.console_rail import trial
from rail_studio.original_control import Task


def label(text="", kind="", wrap=True):
    w = QLabel(text)
    w.setTextFormat(Qt.PlainText)
    w.setWordWrap(wrap)
    w.setObjectName(kind)
    return w


def action(text, slot, kind=""):
    w = QPushButton(text)
    w.setObjectName(kind)
    w.setAutoDefault(False)
    w.setCursor(Qt.PointingHandCursor)
    w.clicked.connect(slot)
    return w


def combo(values):
    w = QComboBox()
    w.addItems(values)
    return w


def line(layout, *widgets):
    row = QHBoxLayout()
    for w in widgets:
        if w is None:
            row.addStretch()
        else:
            row.addWidget(w)
    layout.addLayout(row)
    return row


def field(title, widget):
    group = QWidget()
    layout = QVBoxLayout(group)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(3)
    layout.addWidget(label(title, "muted"))
    layout.addWidget(widget)
    return group


def table(headers):
    w = QTableWidget(0, len(headers))
    w.setHorizontalHeaderLabels(headers)
    w.setEditTriggers(QAbstractItemView.NoEditTriggers)
    w.setSelectionBehavior(QAbstractItemView.SelectRows)
    w.setSelectionMode(QAbstractItemView.SingleSelection)
    w.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
    w.verticalHeader().setDefaultSectionSize(28)
    w.setMinimumHeight(112)
    w.setAlternatingRowColors(True)
    w.setStyleSheet("""
        QTableWidget {background:white;alternate-background-color:#f5f8fd;border:1px solid #dde6f0;
                      gridline-color:#e4ebf4;selection-background-color:#d9eaff;selection-color:#154687}
        QHeaderView::section {background:#edf3fa;color:#385675;border:0;padding:5px;font-size:12px}
    """)
    return w


def add_row(w, values, hint=""):
    i = w.rowCount()
    w.insertRow(i)
    for j, value in enumerate(values):
        item = QTableWidgetItem(str(value))
        item.setTextAlignment(Qt.AlignCenter)
        item.setToolTip(hint or str(value))
        w.setItem(i, j, item)


def confirm(parent, title, text):
    return QMessageBox.warning(parent, title, text, QMessageBox.Yes | QMessageBox.No,
                               QMessageBox.No) == QMessageBox.Yes


def export_csv(parent, result):
    name, _ = QFileDialog.getSaveFileName(parent, "导出校准报告", result.source+"-标定与验收.csv",
                                          "CSV 文件 (*.csv)")
    if name:
        try:
            result.export(name if name.lower().endswith(".csv") else name+".csv")
        except OSError as exc:
            QMessageBox.warning(parent, "导出失败", str(exc))


def fmt(k):
    return "—" if k is None else f"{k:.6f}"


class FitPlot(QWidget):
    """Signed displacement versus measured counts, with holdouts drawn separately."""
    def __init__(self):
        super().__init__()
        self.result = None
        self.setMinimumSize(225, 118)

    def paintEvent(self, event):
        if not self.result:
            return
        r = self.result
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        font = p.font()
        font.setPixelSize(11)
        p.setFont(font)
        x0, x1 = 12, self.width()-12
        y0, y1 = self.height()-23, 24
        lo = min(0, *(min(s.mm, s.pulses/r.k) for s in r.samples))
        hi = max(0, *(max(s.mm, s.pulses/r.k) for s in r.samples))
        def x(v):
            return x0 + (v-lo)*(x1-x0)/(hi-lo)
        def y(v):
            return y0 - (v-lo)*(y0-y1)/(hi-lo)
        p.setPen(QColor("#c4d1e1"))
        p.drawLine(QPointF(x(0), y0), QPointF(x(0), y1))
        p.drawLine(QPointF(x0, y(0)), QPointF(x1, y(0)))
        p.setPen(QPen(QColor("#80aaf5"), 1.6))
        p.drawLine(QPointF(x0, y0), QPointF(x1, y1))
        for s in r.samples:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#2764e7" if s.target_mm is None else "#009984"))
            p.drawEllipse(QPointF(x(s.mm), y(s.pulses/r.k)), 3.6, 3.6)
        p.setPen(QColor("#526881"))
        p.drawText(QRectF(0, 0, self.width(), 18), Qt.AlignCenter, "脉冲数 ↑    蓝色 标定  /  绿色 验收")
        p.drawText(QRectF(0, y0+4, self.width(), 18), Qt.AlignCenter,
                   f"{lo:.4g}     位移 mm →     {hi:.4g}")


class Measurements(QWidget):
    def __init__(self):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.summary = label("", "status")
        layout.addWidget(self.summary)
        self.listing = table(["用途", "脉冲差", "实测 mm", "系数", "目标 mm", "偏差 mm"])
        self.plot = FitPlot()
        row = line(layout, self.listing, self.plot)
        row.setStretch(0, 3)
        row.setStretch(1, 1)
        self.conclusion = label()
        layout.addWidget(self.conclusion)

    def display(self, result):
        self.plot.result = result
        self.plot.setVisible(bool(result))
        self.plot.update()
        self.listing.setRowCount(0)
        self.conclusion.setVisible(False)
        if not result:
            self.summary.setText("尚无样本。单次即可快速校准，多次测量自动拟合，建议正反向各测 3 次。")
            return
        r = result
        self.summary.setText(f"标定 {len(r.fit)} 次   ·   拟合 {fmt(r.k)} pulse/mm"
                             f"      正向 {fmt(r.forward)}    反向 {fmt(r.reverse)}")
        for s in r.samples:
            test = s.target_mm is not None
            diff = s.mm - (s.target_mm if test else s.pulses/r.k)
            hint = (f"读数 {s.first_mm:g} → {s.last_mm:g} mm\nD100  {s.start} → {s.end}"
                    f"\n实测减估算 {s.mm-s.pulses/r.k:+.4f} mm")
            if s.before_reset is not None:
                hint += f"\n自动启动前 D100  {s.before_reset}"
            add_row(self.listing, ["验收" if test else "标定", f"{s.pulses:+d}", f"{s.mm:+.3f}",
                    f"{s.pulses/s.mm:.4f}", f"{s.target_mm:+g}" if test else "—", f"{diff:+.3f}"], hint)
        self.listing.scrollToBottom()
        notes = []
        if r.tests:
            notes.append(f"{'通过' if r.passed else '超差'}   ·   容差 ±{r.tolerance:g} mm"
                         f"   ·   目标误差绝对值  最大 {r.max_error:.3f} / 平均 {r.mean_error:.3f} mm"
                         f"   ·   最大换算误差 {r.max_residual:.3f} mm")
        if r.warnings:
            notes.append("；".join(r.warnings[:2])+"。请核对方向、读数与传动间隙。")
        if notes:
            self.conclusion.setVisible(True)
            self.conclusion.setText("\n".join(notes))
            self.conclusion.setStyleSheet("color:#a44221" if r.warnings or r.tests and not r.passed
                                          else "color:#007969;font-weight:bold")


class HistoryDialog(QDialog):
    def __init__(self, parent, store):
        super().__init__(parent)
        self.store = store
        self.setWindowTitle("校准历史")
        self.resize(840, 525)
        body = QVBoxLayout(self)
        body.addWidget(label("校准历史", "title"))
        body.addWidget(label("选择一次校准查看原始测量和验收结果。恢复后自动沿用此系数，历史记录保留。", "muted"))
        self.records = table(["校准时间", "来源", "pulse/mm", "标定 / 验收", "最大目标误差", "状态"])
        self.records.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        body.addWidget(self.records, 1)
        self.detail = Measurements()
        body.addWidget(self.detail, 1)
        self.restore = action("恢复选中版本", self.apply, "primary")
        self.export = action("导出 CSV", self.save_csv)
        line(body, self.export, None, action("关闭", self.reject), self.restore)
        current = store.load()
        self.items = []
        for key in store.keys():
            try:
                a, r = store.read(key)
                self.items.append((a, r))
                add_row(self.records, [a.date, r.source, fmt(a.k), f"{len(r.fit)} / {len(r.tests)}",
                        f"{r.max_error:.3f} mm", "使用中" if key == current.key else "可恢复"])
            except (ValueError, OSError):
                self.items.append(None)
                add_row(self.records, [key[:15], "—", "—", "—", "—", "记录损坏"])
        self.records.currentCellChanged.connect(self.show_item)
        self.records.selectRow(0)
        self.show_item()

    def selected(self):
        i = self.records.currentRow()
        return self.items[i] if i >= 0 else None

    def show_item(self):
        item = self.selected()
        self.restore.setEnabled(bool(item))
        self.export.setEnabled(bool(item))
        self.detail.display(item[1] if item else None)
        if not item:
            self.detail.summary.setText("请选取有效记录。" if self.items else "尚未保存正式校准。")

    def save_csv(self):
        export_csv(self, self.selected()[1])

    def apply(self):
        a = self.selected()[0]
        if confirm(self, "确认恢复", f"恢复 {a.date} 的系数 {fmt(a.k)} pulse/mm 并用于下次启动？"):
            try:
                self.store.activate(a.key)
            except (ValueError, OSError) as exc:
                QMessageBox.warning(self, "恢复失败", str(exc))
                return
            self.accept()


class CalibrationDialog(QDialog):
    def __init__(self, parent, store, current):
        super().__init__(parent)
        self.store, self.current = store, current
        self.active = store.load()
        self.samples = []
        self.stage = 0
        self.result = self.pending = self.checked = self.busy = None
        self.last_read = None
        self.site_error = False
        self.events = SimpleQueue()
        self.stop = Event()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.setWindowTitle("距离校准  /  Rail Studio")
        self.setObjectName("window")
        self.resize(min(940, self.screen().availableGeometry().width()-40),
                    min(766, self.screen().availableGeometry().height()-60))
        self.setMinimumSize(745, 490)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        self.steps = [label(name, "title", False) for name in ("1  采集标定", "2  独立验证", "3  复核应用")]
        line(layout, self.steps[0], self.steps[1], self.steps[2], None,
             label(f"当前 {fmt(current)}   /   默认 {NOMINAL} pulse/mm", "muted", False))
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        surface = QFrame()
        surface.setObjectName("card")
        scroll.setWidget(surface)
        layout.addWidget(scroll, 1)
        body = QVBoxLayout(surface)
        body.setContentsMargins(14, 12, 14, 12)
        body.setSpacing(8)
        self.form = QWidget()
        body.addWidget(self.form)
        form = QVBoxLayout(self.form)
        form.setContentsMargins(0, 0, 0, 0)
        form.setSpacing(8)
        self.source = combo((CONTROL, WATCH, MANUAL, DEMO))
        self.direction = combo(["正向  →", "←  反向"])
        self.axis = combo(["正向时读数增大", "正向时读数减小"])
        self.geometry_box = field("测距方向", self.axis)
        self.tol = QLineEdit("10")
        self.tolerance_box = field("验收容差 ±mm", self.tol)
        options = line(form, field("数据来源", self.source), field("运动方向", self.direction),
                       self.geometry_box, self.tolerance_box)
        for i in range(4):
            options.setStretch(i, 1)
        self.help = label("", "info")
        form.addWidget(self.help)
        self.motion = QWidget()
        motion = QHBoxLayout(self.motion)
        motion.setContentsMargins(0, 0, 0, 0)
        self.distance = QLineEdit("200")
        self.speed = QLineEdit("20")
        self.lead = QLineEdit("0.05")
        self.speed_box = field("速度 mm/s", self.speed)
        self.lead_box = field("提前停车 s", self.lead)
        self.plan = label("", "muted")
        for w in (field("目标距离 mm", self.distance), self.speed_box, self.lead_box, self.plan):
            motion.addWidget(w, 1)
        form.addWidget(self.motion)
        self.first, self.last = QLineEdit(), QLineEdit()
        self.start, self.end = QLineEdit(), QLineEdit()
        self.readings = QWidget()
        edits = QHBoxLayout(self.readings)
        edits.setContentsMargins(0, 0, 0, 0)
        self.unit = combo(("mm", "cm"))
        self.scale_mm = 1
        edits.addWidget(field("读数单位", self.unit))
        for w, title in [(self.first, "起点读数"), (self.last, "终点读数"),
                         (self.start, "有效起始脉冲"), (self.end, "停稳后脉冲")]:
            edits.addWidget(field(title, w), 1)
        form.addWidget(self.readings)
        self.read_hint = label("", "note")
        form.addWidget(self.read_hint)
        self.attest = QCheckBox()
        form.addWidget(self.attest)
        self.check = action("只读预检", lambda: self.launch(True))
        self.acquire = action("采集", self.launch)
        self.discard = action("放弃本段", self.reset_entry)
        self.add = action("添加样本", self.add_sample, "primary")
        self.tip = label("", "status", False)
        line(form, self.tip, None, self.check, self.acquire, self.discard, self.add)
        self.measure = Measurements()
        body.addWidget(self.measure, 1)
        self.review = label("", "info")
        body.addWidget(self.review)
        self.undo = action("撤销末次", self.undo_last)
        self.export = action("导出 CSV", self.save_csv)
        line(body, label("标定偏差按脉冲估算值计算，验收偏差按目标计算。悬停查看起止值。", "muted", False),
             None, self.undo, self.export)
        self.status = label("", "status")
        self.status.setMinimumHeight(32)
        self.abort = action("停止", self.cancel, "stop")
        line(layout, self.status, self.abort)
        self.back = action("上一步", self.previous)
        self.next = action("进入验证", self.advance, "primary")
        self.close_button = action("关闭", self.reject)
        line(layout, self.close_button, None, self.back, self.next)
        self.source.currentIndexChanged.connect(self.change_source)
        for w in (self.speed, self.distance, self.lead):
            w.textChanged.connect(self.preview)
        self.direction.currentIndexChanged.connect(self.preview)
        self.axis.currentIndexChanged.connect(self.preview)
        self.unit.currentIndexChanged.connect(self.convert_readings)
        self.first.textChanged.connect(self.preview)
        self.last.textChanged.connect(self.preview)
        self.tol.textChanged.connect(self.render)
        self.countdown = QTimer(self)
        self.countdown.timeout.connect(self.update_check)
        self.countdown.start(500)
        self.change_source()

    @property
    def mode(self):
        return self.source.currentText()

    @property
    def sign(self):
        return 1 if self.direction.currentIndex() == 0 else -1

    def message(self, text, error=False):
        self.status.setStyleSheet("color:#b33426;font-weight:bold" if error else "color:#28567a")
        self.status.setText(text)

    def change_source(self):
        self.checked = None
        self.message("选择演练可完整试走流程，模拟结果不会写入设备配置。" if self.mode == DEMO else
                     "直线段可沿运动方向固定测距仪。弯道请读取沿轨刻度，弦长不能直接用作弧长。")
        self.reset_entry()

    def reset_entry(self):
        self.pending = None
        self.checked = None
        self.attest.setChecked(False)
        for w in (self.first, self.last, self.start, self.end):
            w.clear()
        self.render()

    def target(self):
        d = float(self.distance.text())
        if not math.isfinite(d) or d <= 0:
            raise ValueError("请填写正的目标距离")
        return self.sign*d

    def scale(self):
        return self.result.k if self.stage else self.current

    def task(self):
        d = self.target()
        v = float(self.speed.text())
        if not math.isfinite(v) or v <= 0:
            raise ValueError("请输入有效速度")
        task = Task(d, abs(d)/v, self.scale(), float(self.lead.text()))
        task.check_calibration()
        return task

    def convert_readings(self):
        factor = 10 if self.unit.currentText() == "cm" else 1
        old, self.scale_mm = self.scale_mm, factor
        for edit in (self.first, self.last):
            if edit.text():
                try:
                    edit.setText(f"{float(edit.text())*old/factor:.12g}")
                except ValueError:
                    edit.clear()
        self.preview()

    def reading_mm(self, edit):
        value = float(edit.text()) * self.scale_mm
        if not math.isfinite(value):
            raise ValueError("请输入有效的测距读数")
        return value

    def update_check(self):
        if self.mode != CONTROL or self.busy:
            return
        if self.checked is not None and not self.prechecked():
            self.checked = None
            self.message("预检已过期，请重新检查设备。", True)
        ready = self.checked is not None
        self.acquire.setEnabled(ready)
        self.check.setText("只读预检" if not ready else
                           f"预检有效 {math.ceil(120-time.monotonic()+self.checked)} s  /  重新检查")

    def preview(self):
        direction = "正向" if self.sign > 0 else "反向"
        increasing = (self.sign > 0) == (self.axis.currentIndex() == 0)
        change = "增大" if increasing else "减小"
        hint = f"本次{direction}，测距读数应{change}。"
        if self.first.text() and self.last.text():
            try:
                diff = self.reading_mm(self.last) - self.reading_mm(self.first)
                hint += f"  实测行程 {abs(diff):.6g} mm。" if diff and (diff>0)==increasing else "  请核对读数与方向。"
            except ValueError:
                hint += "  请填写完整数字。"
        self.read_hint.setText(hint)
        try:
            if self.mode in (DEMO, CONTROL):
                task = self.task()
                self.plan.setText(f"{task.seconds:.3g} s   ·   {task.hz} Hz\n计划 {task.sign*task.target:+d} 脉冲")
            elif self.stage:
                self.plan.setText(f"按拟合值预计 {round(self.target()*self.scale()):+d} 脉冲")
        except (ValueError, OverflowError):
            self.plan.setText("请核对运动参数")

    def render(self):
        mode, stage = self.mode, self.stage
        pending = self.pending is not None
        running = bool(self.busy)
        auto = mode in (DEMO, CONTROL)
        for i, w in enumerate(self.steps):
            color, bg = ("#fff", "#245fe1") if i == stage else (
                ("#007970", "#dcf5ef") if i < stage else ("#657790", "#e6ecf4"))
            w.setStyleSheet(f"color:{color};background:{bg};border-radius:7px;padding:6px 10px")
        self.form.setVisible(stage < 2)
        self.form.setEnabled(not running)
        self.source.setEnabled(not self.samples and not pending)
        self.geometry_box.setVisible(mode != DEMO)
        self.tolerance_box.setVisible(stage == 1)
        self.tol.setEnabled(not pending and not any(s.target_mm is not None for s in self.samples))
        self.motion.setVisible(auto or stage == 1)
        self.motion.setEnabled(not pending)
        self.direction.setEnabled(not pending)
        self.axis.setEnabled(not pending)
        self.speed_box.setVisible(auto)
        self.lead_box.setVisible(auto)
        self.readings.setVisible(mode != DEMO)
        self.read_hint.setVisible(mode != DEMO)
        self.unit.setEnabled(not pending)
        self.first.setReadOnly(pending)
        self.last.setEnabled(pending or mode == MANUAL)
        for w in (self.start, self.end):
            w.setReadOnly(mode != MANUAL)
        self.attest.setVisible(mode == MANUAL or pending)
        self.attest.setText(("本次为独立验收。" if stage else "") +
            ("已核对方向与沿轨位移，所填区间内计数连续且无清零、溢出。" if mode == MANUAL else
             "已确认现场停稳，起止读数对应本段运动，计数有效。"))
        self.help.setText({
            DEMO: "仅使用内存模拟器，假设真实系数为 52.75 pulse/mm。可修改距离、方向并多次模拟，观察拟合结果。",
            MANUAL: "录入实测起止读数与有符号 D100。自动启动清零时，有效起始脉冲填 0。每行对应一段独立运动。",
            WATCH: "仅采集，不发运动指令。填起点读数并开始采集，等提示起点已锁定后用触摸屏运行一段，停稳后填终点。",
            CONTROL: "低速校准限 1,000 mm、50 mm/s。先填起点并只读预检。确认运动后将写入 PLC。断线可能持续运动，须能独立停车。",
        }[mode] + (" 验收须另走一段，使用拟合系数，目标误差与换算误差都要在容差内。" if stage else ""))
        self.check.setVisible(mode == CONTROL and not pending)
        self.acquire.setVisible(mode != MANUAL and not pending)
        self.acquire.setEnabled(mode != CONTROL or self.prechecked())
        self.acquire.setText({DEMO:"模拟并添加", WATCH:"开始只读采集", CONTROL:"确认实机运动"}.get(mode, ""))
        self.acquire.setStyleSheet("QPushButton:enabled {background:#a53030;color:white}" if mode == CONTROL else
                                   "background:#245fe1;color:white")
        self.update_check()
        self.add.setVisible(mode == MANUAL or pending)
        self.discard.setVisible(pending)
        self.abort.setVisible(running)
        self.abort.setEnabled(not self.stop.is_set())
        self.abort.setText("请求停止" if self.busy == CONTROL else "取消采集")
        self.close_button.setEnabled(not running)
        self.back.setVisible(stage > 0)
        self.review.setVisible(stage == 2)
        self.undo.setVisible(stage != 2)
        self.undo.setEnabled(bool(self.samples) and (not stage or self.samples[-1].target_mm is not None)
                             and not running and not pending)
        self.back.setEnabled(not pending and not running)
        self.next.setText(("进入独立验证", "复核结果",
                           "完成演练" if mode == DEMO else "保存并应用")[stage])
        self.next.setEnabled(False)
        valid = True
        try:
            self.result = Result(self.samples, float(self.tol.text()) if stage else 10.) if self.samples else None
        except (ValueError, OverflowError):
            valid = False
        self.tip.setText("请输入有效的正数容差" if not valid else
                         "停稳后请填写终点读数" if pending else
                         "验收超差，请核对数据" if stage and self.result.tests and not self.result.passed else
                         "先做一次独立验证" if stage and not self.result.tests else
                         "可继续采样，或进入下一步" if self.samples else "采集第一段")
        self.export.setEnabled(bool(self.samples) and valid and not running)
        self.measure.display(self.result)
        if self.result:
            r = self.result
            self.next.setEnabled(valid and not running and not pending and (not stage or r.passed))
            if stage == 2:
                note = "演练结束后原配置保持不变。" if mode == DEMO else "保存后即刻应用，重启自动加载。"
                self.review.setText(f"{mode}   ·   {fmt(self.current)} → {fmt(r.k)} pulse/mm"
                                    f"   ·   变化 {(r.k/self.current-1)*100:+.3f}%\n{note}")
        self.preview()

    def remember(self, s):
        items = self.samples + [s]
        result = Result(items, float(self.tol.text()) if self.stage else 10.)
        self.samples = items
        self.reset_entry()
        self.message(f"已加入第 {len(items)} 段   ·   D100 {s.start} → {s.end}   ·   "
                     f"{'模拟' if self.mode == DEMO else '实测'}位移 {s.mm:+.3f} mm"
                     + ("   ·   验收超差，请核对数据或重新标定" if self.stage and not result.passed else ""),
                     self.stage and not result.passed)

    def add_sample(self):
        if self.busy or self.stage == 2:
            return
        try:
            if not self.attest.isChecked():
                raise ValueError("请先勾选计数与读数确认")
            if self.mode == MANUAL:
                counts = Counts(int(self.start.text()), int(self.end.text()), None, uuid4().hex)
            else:
                counts = self.pending
                if counts is None:
                    raise ValueError("请先采集脉冲")
            first, last = self.reading_mm(self.first), self.reading_mm(self.last)
            if (counts.end-counts.start)*self.sign <= 0:
                raise ValueError("脉冲差与所选运动方向不符")
            if (last-first)*self.sign*(1 if not self.axis.currentIndex() else -1) <= 0:
                raise ValueError("读数变化与方向不符，请检查测距方向和读数")
            self.remember(Sample(self.mode, counts.start, counts.end, first, last,
                                 self.target() if self.stage else None, counts.before_reset, counts.run))
        except (ValueError, OverflowError) as exc:
            self.invalid(exc)

    def invalid(self, exc):
        text = str(exc)
        if "float" in text or "int()" in text:
            text = "请填写完整数字，核对读数单位。脉冲计数须为整数。"
        self.message(text, True)

    def undo_last(self):
        if self.samples and not self.busy and self.pending is None:
            if self.stage and self.samples[-1].target_mm is None:
                self.previous()
                return
            self.samples.pop()
            self.reset_entry()
            self.message("已撤销末次样本。")

    def previous(self):
        if self.busy or self.pending or not self.stage:
            return
        if self.stage == 1 and self.result.tests:
            if not confirm(self, "返回标定", "重新拟合后须重新验收。清除本组验收样本并返回？"):
                return
            self.samples = list(self.result.fit)
        self.stage -= 1
        self.reset_entry()
        self.message("已返回上一步。")

    def advance(self):
        if not self.next.isEnabled() or self.busy or self.pending:
            return
        if self.stage < 2:
            self.stage += 1
            self.reset_entry()
            self.message("请另做一次运动。可更改距离或方向，验收数据不参与拟合。"
                         if self.stage == 1 else "请核对拟合结果及各段偏差。")
        elif self.mode == DEMO:
            self.reject()
        else:
            r = self.result
            warning = "\n请先检查上方一致性提示。" if r.warnings else ""
            if confirm(self, "应用校准结果", f"保存本组实测记录并应用 {fmt(r.k)} pulse/mm？"
                       f"\n该值会影响下次运动的目标脉冲、速度换算和停车阈值。{warning}"):
                try:
                    self.store.save(r)
                except (OSError, ValueError) as exc:
                    self.message("保存失败，原设置未变。"+str(exc), True)
                    return
                self.accept()

    def save_csv(self):
        if self.result:
            export_csv(self, self.result)

    def prechecked(self):
        return self.checked is not None and time.monotonic()-self.checked <= 120

    def launch(self, preflight=False):
        if self.busy or self.pending or self.mode == MANUAL or self.stage == 2:
            return
        mode, sign = self.mode, self.sign
        task = None
        try:
            if self.stage:
                self.target()
                Result(self.samples, float(self.tol.text()))
            if mode in (CONTROL, DEMO):
                task = self.task()
            if mode in (WATCH, CONTROL):
                if not self.first.text().strip():
                    raise ValueError("请先输入起点读数")
                self.reading_mm(self.first)
        except (ValueError, OverflowError) as exc:
            self.invalid(exc)
            return
        if mode == CONTROL:
            if self.active.warning:
                self.message(self.active.warning, True)
                return
            if not preflight:
                if not self.prechecked():
                    self.message("请先完成只读预检，两分钟内可确认一次运动。", True)
                    return
                if not confirm(self, "校准 · 确认实机运动",
                    f"192.168.1.5 / 站号 1    {self.direction.currentText()}    {task.mm:+g} mm    {task.seconds:g} s\n"
                    f"起点 {self.first.text()} {self.unit.currentText()}    {self.read_hint.text()}\n"
                    f"{fmt(task.k)} pulse/mm    {task.hz} Hz    提前停车 {task.lead:g} s\n"
                    "会临时写 D502、M500 并触发 M11、M12。断线可能持续运动。\n"
                    "确认方向、行程、速度及制停余量，现场有人能独立停车，无人同时操作触摸屏。下发本次指令？"):
                    return
                if not self.prechecked():
                    self.message("预检已过期，请重新检查。", True)
                    return
        elif preflight:
            return
        self.checked = None
        self.busy = "预检" if preflight else mode
        self.stop.clear()
        self.render()
        self.message("正在执行只读预检…" if preflight else "正在准备采集…")
        def run():
            try:
                if preflight:
                    _, info = trial("check", task, self.stop, self.events.put)
                    if info["error"]:
                        raise RuntimeError(info["error"])
                    value = info["checked_at"]
                else:
                    value = capture(mode, task, sign, self.stop, self.events.put)
                self.events.put((value, ""))
            except Exception as exc:
                self.events.put((None, str(exc) or type(exc).__name__))
        self.timer.start(40)
        Thread(target=run, daemon=False).start()

    def poll(self):
        while not self.events.empty():
            item = self.events.get()
            if isinstance(item, dict):
                if "issue" in item:
                    self.message(item["issue"]+"，请立即核实现场状态。", True)
                else:
                    if self.busy != DEMO:
                        self.last_read = item["pc_time"][11:19], item["read_ms"]
                    if not self.stop.is_set():
                        self.message(f"{item['phase']}    ·    D100  {item['D100']:+d} pulse    ·    {item['read_ms']:.1f} ms / 轮"
                                     + ("    ·    取消采集不会停止电机" if self.busy == WATCH else ""))
                continue
            value, error = item
            self.timer.stop()
            job, self.busy = self.busy, None
            if job != DEMO:
                self.site_error = bool(error)
            self.render()
            if error or self.stop.is_set():
                if job in (WATCH, CONTROL):
                    self.first.clear()
                extra = {WATCH:"仅结束记录，不会停止电机。", CONTROL:"请立即核对现场停机及参数。"}
                self.message((error or "已取消")+"  "+extra.get(job, ""), True)
            elif job == "预检":
                self.checked = value
                self.message("只读预检通过，2 分钟内可确认一次实机运动。")
                self.update_check()
            elif job == DEMO:
                counts = value
                try:
                    self.remember(Sample(DEMO, counts.start, counts.end, 1000.,
                        1000. + round((counts.end-counts.start)/52.75, 3),
                        self.target() if self.stage else None, counts.before_reset, counts.run))
                except (ValueError, OverflowError) as exc:
                    self.invalid(exc)
            else:
                self.pending = counts = value
                self.start.setText(str(counts.start))
                self.end.setText(str(counts.end))
                self.render()
                self.last.setFocus()
                self.message(f"脉冲变化 {counts.end-counts.start:+d}。请确认停稳后输入终点读数。"
                             + (f"自动启动前 D100 为 {counts.before_reset}，按零起算。"
                                if counts.before_reset is not None else ""))
            return

    def cancel(self):
        self.stop.set()
        self.abort.setEnabled(False)
        self.message("已请求停止，请现场确认停机。" if self.busy == CONTROL else
                     "正在取消采集，不会停止电机。", True)

    def reject(self):
        if self.busy:
            self.cancel()
            return
        if (self.samples or self.pending) and self.mode != DEMO:
            if not confirm(self, "放弃校准", "关闭后本次未保存的校准数据将丢失。确定关闭？"):
                return
        super().reject()
