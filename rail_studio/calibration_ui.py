"""Qt workflow for measuring, verifying and restoring the pulse scale."""
import json
import math
import re
import time
from dataclasses import replace
from queue import SimpleQueue
from threading import Event, Thread
from uuid import uuid4

from PySide6.QtCore import Qt, QTimer, QRectF, QPointF, QSignalBlocker
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QFileDialog, QFrame,
    QHeaderView, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from rail_studio.calibration import MANUAL, WATCH, CONTROL, Sample, Result, write_json
from rail_studio.calibration_capture import Counts, capture
from rail_studio.console_rail import trial
from rail_studio.limits import TRIAL_DISTANCE_MM, CALIBRATION_SPEEDS, CALIBRATION_ENABLED
from rail_studio.original_control import Task
from rail_studio.plc_link import IP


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
    title = "标定与验收" if result.fit else "独立验证"
    name, _ = QFileDialog.getSaveFileName(parent, "导出校准报告", result.source+"-"+title+".csv",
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
        self.plot.setVisible(bool(result and result.fit))
        self.plot.update()
        self.listing.setRowCount(0)
        self.conclusion.setVisible(False)
        if not result:
            self.summary.setText("尚无样本。单次即可快速校准，多次测量自动拟合，建议正反向各测 3 次。")
            return
        r = result
        self.summary.setText(f"标定 {len(r.fit)} 次   ·   拟合 {fmt(r.k)} pulse/mm"
                             f"      正向 {fmt(r.forward)}    反向 {fmt(r.reverse)}" if r.fit else
                             f"独立验证 {len(r.tests)} 次   ·   固定 {fmt(r.k)} pulse/mm")
        for s in r.samples:
            test = s.target_mm is not None
            diff = s.mm - (s.target_mm if test else s.pulses/r.k)
            hint = (f"读数 {s.first_mm:g} → {s.last_mm:g} mm\nD100  {s.start} → {s.end}"
                    f"\n实测减估算 {s.mm-s.pulses/r.k:+.4f} mm")
            if s.goal_mm is not None:
                hint += f"\n目标位置 {s.goal_mm:g} mm，预测位置 {s.prediction(r.k):g} mm"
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


def positions(text, scale):
    """Positions in the instrument's coordinate system, converted to mm."""
    if not text.strip():
        return []
    parts = re.split(r"\s*[,，、;；]\s*|\s+", text.strip())
    try:
        values = [float(part)*scale for part in parts]
    except ValueError:
        raise ValueError("目标位置请用逗号或空格分隔，不能留空。") from None
    if not all(math.isfinite(value) for value in values):
        raise ValueError("目标位置须为有限数。")
    return values


def reading(edit, scale):
    try:
        value = float(edit.text()) * scale
    except ValueError:
        value = math.nan
    if not math.isfinite(value):
        raise ValueError("请填写有效的位置读数。")
    return value


class CalibrationDialog(QDialog):
    def __init__(self, parent, store, current):
        super().__init__(parent)
        self.store, self.current = store, current
        self.active = store.load()
        self.verifying = False
        self.candidate = None  # Completed fit held fixed throughout its independent check.
        self.samples = []
        self.result = self.pending = self.busy = None
        self.last_read = None
        self.site_error = False
        self.events = SimpleQueue()
        self.stop = Event()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)

        self.setWindowTitle("距离校准  /  Rail Studio")
        self.setObjectName("window")
        self.resize(min(850, self.screen().availableGeometry().width()-40),
                    min(610, self.screen().availableGeometry().height()-60))
        self.setMinimumWidth(715)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)
        self.fit_button = action("标定", lambda: self.switch(False))
        self.verify_button = action("验证", lambda: self.switch(True))
        for button in (self.fit_button, self.verify_button):
            button.setCheckable(True)
            button.setMinimumWidth(90)
        self.scale_label = label("", "note", False)
        self.more = action("高级设置", self.toggle_options)
        self.more.setCheckable(True)
        line(layout, self.fit_button, self.verify_button, self.scale_label, None, self.more)

        surface = QFrame()
        surface.setObjectName("card")
        layout.addWidget(surface, 1)
        body = QVBoxLayout(surface)
        body.setContentsMargins(14, 12, 14, 12)
        body.setSpacing(10)
        self.options = QWidget()
        row = QHBoxLayout(self.options)
        row.setContentsMargins(0, 0, 0, 0)
        self.source = combo((CONTROL, WATCH, MANUAL))
        self.axis = combo(["正向读数增大", "正向读数减小"])
        self.unit = combo(("mm", "cm"))
        self.speed = QComboBox()
        for v in CALIBRATION_SPEEDS:
            enabled = v in CALIBRATION_ENABLED
            self.speed.addItem(f"{v}" if enabled else f"{v} · 待验证", v)
            self.speed.model().item(self.speed.count()-1).setEnabled(enabled)
        self.lead = QLineEdit("0.05")
        self.tol = QLineEdit("10")
        self.speed_box = field("速度上限 mm/s", self.speed)
        self.lead_box = field("提前停车 s", self.lead)
        self.tol_box = field("容差 ±mm", self.tol)
        for box in (field("数据来源", self.source), field("测距方向", self.axis),
                    field("位置单位", self.unit), self.speed_box, self.lead_box, self.tol_box):
            row.addWidget(box)
        body.addWidget(self.options)
        self.options.hide()
        self.preferences = store.root/"calibration_readings.json"
        try:
            prefs = json.loads(self.preferences.read_text(encoding="utf-8"))
            if prefs["unit"] in ("mm", "cm") and type(prefs["decreasing"]) is bool:
                self.unit.setCurrentText(prefs["unit"])
                self.axis.setCurrentIndex(int(prefs["decreasing"]))
        except (OSError, ValueError, TypeError, KeyError):
            pass
        self.scale_mm = 10 if self.unit.currentText() == "cm" else 1

        self.first = QLineEdit()
        self.targets = QLineEdit()
        self.first.setMaximumWidth(170)
        self.first_title = label("", "note", False)
        self.targets_title = label("", "note", False)
        line(body, self.first_title, self.first, self.targets_title, self.targets).setStretch(3, 1)
        self.listing = table([""]*6)
        self.listing.verticalHeader().setDefaultSectionSize(34)
        self.listing.setSelectionMode(QAbstractItemView.NoSelection)
        self.listing.setFocusPolicy(Qt.NoFocus)
        body.addWidget(self.listing, 1)
        self.summary = label("", "info")
        body.addWidget(self.summary)

        self.manual = QWidget()
        row = QHBoxLayout(self.manual)
        row.setContentsMargins(0, 0, 0, 0)
        self.start, self.end = QLineEdit(), QLineEdit()
        self.attest = QCheckBox("已核对读数，计数连续且无清零、溢出")
        row.addWidget(field("有效起始脉冲", self.start))
        row.addWidget(field("停稳后脉冲", self.end))
        row.addWidget(self.attest)
        body.addWidget(self.manual)

        self.progress = label("", "title")
        self.last_title = label("", "note", False)
        self.last = QLineEdit()
        self.last.setMaximumWidth(145)
        self.discard = action("放弃本段", self.discard_entry)
        self.add = action("确认停稳并记录", self.add_sample, "primary")
        self.acquire = action("运动至下一位置", self.launch, "primary")
        self.abort = action("请求停止", self.cancel, "stop")
        line(layout, self.progress, self.last_title, self.last, self.discard,
             self.add, self.acquire, self.abort).setStretch(0, 1)
        self.status = label("", "status")
        self.status.setMinimumHeight(23)
        layout.addWidget(self.status)
        self.close_button = action("关闭", self.reject)
        self.restart = action("新一组", self.new_group)
        self.undo = action("更正末次", self.undo_last)
        self.details = action("结果详情", self.show_details)
        self.export = action("导出 CSV", self.save_csv)
        self.next = action("验证新系数", self.advance, "primary")
        line(layout, self.close_button, self.restart, self.undo, None, self.details, self.export, self.next)

        self.source.currentIndexChanged.connect(self.change_source)
        self.axis.currentIndexChanged.connect(self.save_preferences)
        self.unit.currentIndexChanged.connect(self.convert_readings)
        self.speed.currentIndexChanged.connect(self.render)
        for edit in (self.first, self.targets, self.lead, self.tol):
            edit.textChanged.connect(self.render)
        self.last.returnPressed.connect(self.add_sample)
        self.render()

    @property
    def mode(self):
        return self.source.currentText()

    @property
    def k(self):
        return self.candidate.k if self.candidate else self.current

    @property
    def axis_sign(self):
        return -1 if self.axis.currentIndex() else 1

    def message(self, text, error=False):
        self.status.setStyleSheet("color:#b33426;font-weight:bold" if error else "color:#28567a")
        self.status.setText(text)

    def toggle_options(self):
        self.options.setVisible(self.more.isChecked())
        self.render()

    def save_preferences(self):
        self.render()
        try:
            write_json(self.preferences, {"unit": self.unit.currentText(), "decreasing": self.axis_sign < 0})
        except OSError as exc:
            self.message(f"测距设置仅本次有效，未能保存。{exc}", True)

    def convert_readings(self):
        new_scale = 10 if self.unit.currentText() == "cm" else 1
        try:
            goals = positions(self.targets.text(), self.scale_mm)
            values = [(w, reading(w, self.scale_mm)) for w in (self.first, self.last) if w.text().strip()]
        except ValueError as exc:
            with QSignalBlocker(self.unit):
                self.unit.setCurrentText("mm" if self.scale_mm == 1 else "cm")
            self.message(str(exc), True)
            return
        self.scale_mm = new_scale
        for edit, value in values:
            edit.setText(self.display(value))
        self.set_goals(goals)
        self.save_preferences()

    def display(self, mm):
        return f"{mm/self.scale_mm:.12g}"

    def set_goals(self, goals):
        self.targets.setText(", ".join(self.display(v) for v in goals))

    def change_source(self):
        self.clear_entry()
        self.render()

    def clear_entry(self):
        self.pending = None
        self.attest.setChecked(False)
        for edit in (self.last, self.start, self.end):
            edit.clear()

    def discard_entry(self):
        self.clear_entry()
        self.first.clear()
        self.render()
        self.message("本段已放弃。请重新测量当前位置。")

    def switch(self, verifying):
        if self.busy or self.pending or verifying == self.verifying:
            self.render()
            return
        if verifying and self.samples:
            if self.targets.text().strip():
                self.render()
                self.message("请先完成本组标定，或清空剩余目标。", True)
                return
            self.candidate = self.result
            self.samples = []
        elif not verifying:
            if self.samples and not confirm(self, "返回标定", "将清除本组验证读数，返回标定？"):
                self.render()
                return
            self.samples = list(self.candidate.fit) if self.candidate else []
            self.candidate = None
        self.verifying = verifying
        self.result = Result(self.samples) if self.samples else None
        self.clear_entry()
        self.render()

    def new_group(self):
        if self.samples or self.candidate:
            if not confirm(self, "新一组", "将清除本次标定和验证读数，重新开始？"):
                return
        if self.candidate:
            self.verifying = False
        self.samples = []
        self.candidate = self.result = None
        self.first.clear()
        self.targets.clear()
        self.clear_entry()
        self.render()

    def target(self):
        first = reading(self.first, self.scale_mm)
        goals = positions(self.targets.text(), self.scale_mm)
        if not goals:
            raise ValueError("请填写目标位置。")
        d = (goals[0] - first) * self.axis_sign
        if not math.isfinite(d) or not d:
            raise ValueError("下一目标须与当前位置不同。")
        return d

    def task(self):
        d = self.target()
        if abs(d) > TRIAL_DISTANCE_MM:
            raise ValueError(f"本段超过校准上限 {TRIAL_DISTANCE_MM} mm，请调整下一目标。")
        v = self.speed.currentData()
        try:
            lead = float(self.lead.text())
        except ValueError:
            raise ValueError("请在高级设置中核对提前停车时间。") from None
        seconds = max(1., abs(d)/v)
        if seconds > 120:
            raise ValueError("本段超过 120 s，请调整下一目标或速度。")
        return Task(d, seconds, self.k, lead, map_zones=True, calibration_speed=v)

    def tolerance(self):
        if not self.verifying:
            return 10.
        try:
            value = float(self.tol.text())
        except ValueError:
            value = math.nan
        if not math.isfinite(value) or value <= 0:
            raise ValueError("请在高级设置中填写有效的正数容差。")
        return value

    def render(self):
        mode = self.mode
        running = bool(self.busy)
        locked = running or self.pending is not None
        manual = mode == MANUAL
        recording = manual or self.pending is not None
        unit = self.unit.currentText()
        self.fit_button.setChecked(not self.verifying)
        self.verify_button.setChecked(self.verifying)
        self.scale_label.setText(("验证新系数" if self.candidate else "验证当前系数") +
                                 f"  {fmt(self.k)} pulse/mm" if self.verifying else "")
        self.more.setText(f"{self.axis.currentText()}   ·   高级设置 " + ("▴" if self.more.isChecked() else "▾"))
        for w in (self.fit_button, self.verify_button, self.options, self.more, self.restart):
            w.setEnabled(not locked)
        self.source.setEnabled(not self.samples and not self.candidate)
        self.axis.setEnabled(not self.samples and not self.candidate)
        self.speed_box.setVisible(mode == CONTROL)
        self.lead_box.setVisible(mode == CONTROL)
        self.tol_box.setVisible(self.verifying)
        self.tol.setEnabled(not self.samples)
        self.first.setReadOnly(locked)
        self.targets.setReadOnly(locked)
        self.first_title.setText(f"当前位置 ({unit})")
        self.targets_title.setText(("剩余目标" if self.samples else "目标位置") + f" ({unit})")
        self.targets.setPlaceholderText("可留空，按实测位置标定" if manual and not self.verifying else
                                        "按顺序输入，用逗号或空格分隔")
        self.manual.setVisible(manual)
        self.close_button.setEnabled(not running)
        done = bool(self.samples) and not self.targets.text().strip() and not locked
        self.acquire.setVisible(not recording and not running and not done)
        self.acquire.setText("运动至下一位置" if mode == CONTROL else "开始只读采集")
        self.abort.setVisible(running)
        self.abort.setEnabled(not self.stop.is_set())
        self.abort.setText({CONTROL: "请求停止", WATCH: "取消采集"}.get(self.busy, "取消预检"))
        self.last_title.setText(f"实测位置 ({unit})")
        for w in (self.last_title, self.last, self.add):
            w.setVisible(recording)
        self.add.setText("记录读数" if manual else "确认停稳并记录")
        self.discard.setVisible(self.pending is not None)
        self.undo.setVisible(bool(self.samples) and not locked)
        self.restart.setVisible(bool(self.samples or self.candidate))
        for w in (self.details, self.export):
            w.setVisible(bool(self.result or self.candidate) and not running)
        self.next.setVisible(done and (not self.verifying or bool(self.candidate)))
        self.next.setText("保存并应用" if self.verifying else "验证新系数")
        self.next.setEnabled(done and (not self.verifying or bool(self.candidate and self.result.passed)))

        self.show_summary(done)
        self.preview(done)

    def preview(self, done):
        try:
            goals = positions(self.targets.text(), self.scale_mm)
        except ValueError as exc:
            self.show_rows([])
            self.progress.setText("请检查目标位置")
            self.acquire.setEnabled(False)
            self.message(str(exc), True)
            return
        self.show_rows(goals)
        n = len(self.samples)
        self.progress.setText(f"第 {n+1} / {n+len(goals)} 段" if goals else
                              f"已完成 {n} 段" if n else "准备采集")
        self.acquire.setEnabled(False)
        if self.busy:
            return
        if self.pending:
            self.message("请核对现场已停稳，填入本段实测位置。确认后不会自动运动。")
        elif self.mode == MANUAL and not goals and not self.verifying:
            self.message("手动录入沿轨读数和有符号脉冲。自动启动清零时，起始脉冲填 0。")
        elif not goals or not self.first.text().strip():
            self.message("可追加目标位置继续采集。" if done else
                         "请填写停稳后的当前位置和验证目标。验证读数不参与拟合。" if self.verifying else
                         "请填写停稳后的当前位置和目标位置，每次只走一段。")
        else:
            try:
                self.tolerance()
                d = self.target()
                direction = "正向" if d > 0 else "反向"
                unit = self.unit.currentText()
                self.progress.setText(f"第 {n+1} / {n+len(goals)} 段   ·   {direction}至 {self.display(goals[0])} {unit}")
                if self.mode == CONTROL:
                    self.task()
                self.acquire.setEnabled(True)
                self.message({CONTROL: f"本段 {abs(d):g} mm，点击后先预检，确认后运动。仅限直线，须能独立停车。",
                              WATCH: "仅采集，不发运动指令。起点锁定后用触摸屏运行一段并停车。",
                              MANUAL: "请核对本段读数与有符号脉冲。"}[self.mode])
            except (ValueError, OverflowError) as exc:
                self.message(str(exc), True)

    def show_rows(self, goals):
        w = self.listing
        unit = self.unit.currentText()
        w.setHorizontalHeaderLabels([f"目标位置 ({unit})", f"实测位置 ({unit})", f"预测位置 ({unit})",
                                     "预测误差 (mm)", "到位误差 (mm)", "状态"])
        w.setColumnHidden(2, not self.verifying)
        w.setColumnHidden(3, not self.verifying)
        w.setRowCount(0)
        for s in self.samples:
            error = None if s.goal_mm is None else s.last_mm-s.goal_mm
            predicted = s.prediction(self.k)
            residual = s.last_mm-predicted
            state = "已记录"
            if self.verifying:
                state = "通过" if max(abs(error), abs(residual)) <= self.result.tolerance else "超差"
            add_row(w, ["—" if s.goal_mm is None else self.display(s.goal_mm), self.display(s.last_mm),
                        self.display(predicted), f"{residual:+.3f}", "—" if error is None else f"{error:+.3f}", state],
                    f"本段起点 {self.display(s.first_mm)} {unit}，误差为实测读数减预测或目标读数。")
            w.item(w.rowCount()-1, 5).setForeground(QColor("#b33426" if state == "超差" else "#007970"))
        if not goals:
            w.scrollToBottom()
            return
        state = "待录入" if self.pending or self.mode == MANUAL else "待采集" if self.mode == WATCH else "待运动"
        if self.busy:
            state = {"预检": "预检中", CONTROL: "运动中", WATCH: "采集中"}[self.busy]
        for i, goal in enumerate(goals):
            add_row(w, [self.display(goal), "—", "—", "—", "—", "等待" if i else state])
        for col in range(w.columnCount()):
            item = w.item(len(self.samples), col)
            item.setBackground(QColor("#e7f0ff"))
            item.setForeground(QColor("#1557bd"))
        w.scrollToItem(w.item(len(self.samples), 0))

    def show_summary(self, done):
        self.summary.hide()
        if not self.result:
            return
        r = self.result
        if self.verifying:
            state = "超差" if not r.passed else "通过" if done else f"已测 {len(self.samples)} 段"
            text = (f"{state}（±{r.tolerance:g} mm）   "
                    f"预测误差  平均 {r.mean_residual:.3f} / 最大 {r.max_residual:.3f} mm    "
                    f"到位误差  平均 {r.mean_error:.3f} / 最大 {r.max_error:.3f} mm  ·  均为绝对值")
        elif done:
            text = (f"当前 {fmt(self.current)}   →   新系数 {fmt(r.k)} pulse/mm"
                    f"    变化 {(r.k/self.current-1)*100:+.3f}%    独立验证通过后可应用")
            if r.warnings:
                text += "\n" + "、".join(r.warnings[:2]) + "，请核对读数。"
        else:
            return
        self.summary.setText(text)
        self.summary.show()

    def analyze(self, samples):
        prior = self.candidate.samples if self.candidate else ()
        fixed = self.current if self.verifying and not self.candidate else None
        return Result((*prior, *samples), self.tolerance(), fixed_k=fixed)

    def add_sample(self):
        if self.busy or (self.mode != MANUAL and not self.pending):
            return
        try:
            first = reading(self.first, self.scale_mm)
            last = reading(self.last, self.scale_mm)
            goals = positions(self.targets.text(), self.scale_mm)
            if self.mode == MANUAL:
                if not self.attest.isChecked():
                    raise ValueError("请先确认读数与计数连续性。")
                try:
                    counts = Counts(int(self.start.text()), int(self.end.text()), None, uuid4().hex)
                except ValueError:
                    raise ValueError("脉冲计数须为整数。") from None
            else:
                counts = self.pending
            d = self.target() if goals or self.verifying or self.mode != MANUAL else (last-first)*self.axis_sign
            if (counts.end-counts.start)*d <= 0:
                raise ValueError("脉冲与运动方向不符，请核对测距方向。")
            if (last-first)*self.axis_sign*d <= 0:
                raise ValueError("实测位置与运动方向不符，请核对读数。")
            sample = Sample(self.mode, counts.start, counts.end, first, last,
                            d if self.verifying else None, counts.before_reset, counts.run,
                            goals[0] if goals else None)
            result = self.analyze([*self.samples, sample])
        except (ValueError, OverflowError) as exc:
            self.message(str(exc), True)
            return
        self.samples.append(sample)
        self.result = result
        self.clear_entry()
        self.set_goals(goals[1:])
        self.first.setText(self.display(last))
        self.render()
        if not self.targets.text().strip():
            self.targets.setFocus()

    def undo_last(self):
        if not self.samples or self.busy or self.pending:
            return
        try:
            goals = positions(self.targets.text(), self.scale_mm)
        except ValueError as exc:
            self.message(str(exc), True)
            return
        s = self.samples.pop()
        self.result = self.analyze(self.samples) if self.samples else None
        if s.goal_mm is not None:
            goals.insert(0, s.goal_mm)
        self.set_goals(goals)
        self.first.setText(self.display(s.first_mm))
        self.last.setText(self.display(s.last_mm))
        if self.mode == MANUAL:
            self.start.setText(str(s.start))
            self.end.setText(str(s.end))
            self.attest.setChecked(False)
        else:
            self.pending = Counts(s.start, s.end, s.before_reset, s.run)
        self.render()
        self.last.setFocus()
        self.last.selectAll()

    def advance(self):
        if self.busy or self.pending or not self.samples or self.targets.text().strip():
            return
        if not self.verifying:
            self.switch(True)
            self.targets.setFocus()
            return
        r = self.result
        if not self.candidate or not r.passed:
            return
        warning = "\n" + "、".join(r.warnings[:2]) if r.warnings else ""
        if not confirm(self, "应用校准结果",
                       f"保存本组实测记录并应用 {fmt(self.current)} → {fmt(r.k)} pulse/mm？\n"
                       f"该值会影响下次运动的目标脉冲、速度换算和停车阈值。{warning}"):
            return
        try:
            self.store.save(r)
        except (OSError, ValueError) as exc:
            self.message("保存失败，原设置未变。"+str(exc), True)
            return
        self.accept()

    def show_details(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("测量详情 · 位移及偏差按导轨正方向计")
        dialog.resize(815, 420)
        layout = QVBoxLayout(dialog)
        measure = Measurements()
        layout.addWidget(measure)
        measure.display(self.result or self.candidate)
        line(layout, None, action("关闭", dialog.accept))
        dialog.exec()
        dialog.deleteLater()

    def save_csv(self):
        export_csv(self, self.result or self.candidate)

    def launch(self):
        if self.busy or self.pending or self.mode == MANUAL:
            return
        try:
            self.tolerance()
            if self.mode == CONTROL:
                if self.active.warning:
                    raise ValueError(self.active.warning)
                self.run_job("预检", self.task())
            else:
                self.run_job(WATCH, None, 1 if self.target() > 0 else -1)
        except (ValueError, OverflowError) as exc:
            self.message(str(exc), True)

    def run_job(self, job, task, sign=None):
        self.busy = job
        self.stop.clear()
        self.render()
        self.message("正在执行只读预检…" if job == "预检" else "正在准备采集…")

        def run():
            try:
                if job == "预检":
                    _, info = trial("check", task, self.stop, self.events.put)
                    if info["error"]:
                        raise RuntimeError(info["error"])
                    value = info["checked_at"], replace(task, start_inputs=info["checked_inputs"],
                        zones=info["checked_zones"], checked_position=info["checked_position"])
                else:
                    value = capture(job, task, sign, self.stop, self.events.put)
                self.events.put((value, ""))
            except Exception as exc:
                self.events.put((None, str(exc) or type(exc).__name__))
        self.timer.start(40)
        Thread(target=run, daemon=False).start()

    def confirm_move(self, checked, task):
        # Keep the inputs locked until this one preflight has been consumed.
        unit = self.unit.currentText()
        goal = positions(self.targets.text(), self.scale_mm)[0]
        direction = "正向" if task.sign > 0 else "反向"
        approved = time.monotonic()-checked <= 120 and confirm(self, "距离校准 · 确认本段实机运动",
            f"第 {len(self.samples)+1} 段    {self.first.text()} → {self.display(goal)} {unit}"
            f"    {self.axis.currentText()}\n"
            f"{direction} {abs(task.mm):g} mm    {task.speed:g} mm/s    提前停车 {task.lead:g} s\n"
            f"{task.input_notice()}{task.confirmation()}"
            f"{IP} / 站号 1    涉及 D502、D504、D510、D512、M500 和 M11、M12。断线可能持续运动。\n"
            "请确认直线行程与制停余量，现场有人能独立停车，无人同时操作触摸屏。仅执行这一段？")
        if self.stop.is_set() or time.monotonic()-checked > 120 or not approved:
            self.busy = None
            self.render()
            self.message("预检已过期，请重新发起本段运动。" if time.monotonic()-checked > 120 else
                         "已取消，未发出运动指令。")
            return
        self.run_job(CONTROL, task, task.sign)

    def poll(self):
        while not self.events.empty():
            item = self.events.get()
            if isinstance(item, dict):
                if "issue" in item:
                    self.message(item["issue"]+"，请立即核实现场状态。", True)
                else:
                    self.last_read = item["pc_time"][11:19], item["read_ms"]
                    if not self.stop.is_set():
                        self.message(item["phase"] + ("  ·  取消采集不会停止电机" if self.busy == WATCH else ""))
                continue
            value, error = item
            self.timer.stop()
            job = self.busy
            self.site_error = bool(error)
            if job == "预检" and not error and not self.stop.is_set():
                self.confirm_move(*value)
                return
            self.busy = None
            if error or self.stop.is_set():
                if job in (WATCH, CONTROL):
                    self.first.clear()
                extra = {"预检": "未发出运动指令。", WATCH: "仅结束记录，不会停止电机。",
                         CONTROL: "请立即核对现场停机及参数。"}
                self.render()
                self.message((error or "已取消")+"  "+extra.get(job, ""), True)
            else:
                self.pending = value
                self.render()
                self.last.setFocus()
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
        if self.samples or self.pending or self.candidate:
            if not confirm(self, "关闭距离校准", "关闭后本次未保存的读数将丢失。确定关闭？"):
                return
        super().reject()
