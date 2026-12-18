"""Qt speed setup. Opening this window only reads the in-memory simulator."""
from queue import SimpleQueue
from threading import Thread

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QDialog, QFrame, QGridLayout, QLineEdit, QVBoxLayout

from rail_studio.calibration_ui import action, confirm, label, line
from rail_studio.limits import TRIAL_MM_S, TRIAL_HZ
from rail_studio.original_control import IP
from rail_studio.zone_settings import KEYS, NAMES, ZoneSettings, to_hz


class SpeedDialog(QDialog):
    def __init__(self, parent, k, config_warning=""):
        super().__init__(parent)
        self.setWindowTitle("设备速度设置")
        self.setObjectName("window")
        self.resize(825, 550)
        self.k = k
        self.config_warning = config_warning
        self.demo = ZoneSettings(k)
        self.device = self.demo
        self.busy = False
        self.events = SimpleQueue()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)
        self.source = label("", "title", False)
        self.offline = action("返回离线演练", self.simulate)
        self.read_live = action("读取现场速度", self.read_device)
        line(layout, self.source, None, self.offline, self.read_live)

        frame = QFrame()
        frame.setObjectName("card")
        layout.addWidget(frame)
        panel = QVBoxLayout(frame)
        panel.setContentsMargins(16, 14, 16, 14)
        panel.setSpacing(10)
        self.note = label("", "info")
        panel.addWidget(self.note)
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(9)
        panel.addLayout(grid)
        for col, title in enumerate(("分区", "当前 Hz", "折算 mm/s", "新设 mm/s", "写入预览 Hz", "原始备份 Hz")):
            grid.addWidget(label(title, "muted", False), 0, col)
        self.current, self.velocities, self.edits, self.targets, self.original = [], [], [], [], []
        for i, (name, key) in enumerate(zip(NAMES, KEYS), 1):
            grid.addWidget(label(f"{name}   {key}", "", False), i, 0)
            for col, group in [(1, self.current), (2, self.velocities), (4, self.targets), (5, self.original)]:
                cell = label("—", "", False)
                group.append(cell)
                grid.addWidget(cell, i, col)
            edit = QLineEdit()
            edit.setPlaceholderText("保持原值")
            edit.setMaximumWidth(132)
            edit.setMaxLength(12)
            self.edits.append(edit)
            grid.addWidget(edit, i, 3)
            edit.textChanged.connect(self.preview)
        self.preset = action("填入校准速度 20 mm/s", self.fill)
        self.clear = action("清空输入", self.clear_inputs)
        line(panel, self.preset, self.clear, None, label(f"换算系数  {k:.6f} pulse/mm", "muted", False))
        self.plan = label("", "status")
        self.plan.setMinimumHeight(35)
        panel.addWidget(self.plan)
        self.backup = label("", "muted")
        panel.addWidget(self.backup)

        self.status = label("", "status")
        self.status.setMinimumHeight(48)
        layout.addWidget(self.status, 1)
        self.restore = action("恢复原始速度", lambda: self.submit(True))
        self.apply = action("应用", lambda: self.submit(False), "primary")
        self.close_btn = action("关闭", self.reject)
        line(layout, self.close_btn, None, self.restore, self.apply)
        self.simulate()

    def message(self, text, error=False):
        self.status.setText(text)
        self.status.setStyleSheet("color:#a52c25;font-weight:bold" if error else "color:#24547a")

    def simulate(self):
        if self.busy:
            return
        self.device = self.demo
        self.device.read()
        self.clear_inputs()
        self.display()
        self.message("演练使用模拟器，不连接导轨。点击「读取现场速度」才会连接 PLC，只读不写。")

    def read_device(self):
        if self.busy:
            return
        self.device = ZoneSettings(self.k, live=True)
        self.clear_inputs()
        self.run(self.device.read, False)

    def clear_inputs(self):
        for edit in self.edits:
            edit.clear()

    def fill(self):
        for edit in self.edits:
            edit.setText("20")
        self.message("已填入四区校准速度。请核对预览，当前还未写入。")

    def display(self):
        live = self.device.live
        self.source.setText(f"现场设备    {IP}  /  站号 1" if live else "离线演练    ·    模拟分区速度")
        self.source.setStyleSheet("color:#a53226" if live else "color:#1852ae")
        self.note.setText("现场设置会改变设备参数。D502 也可能影响点动。仅在设备静止、有人值守且触摸屏无人操作时写入。"
                          if live else "演练初始值为四区各 5,249 Hz。可以单独调整任一分区，也可以填入统一校准速度，再尝试恢复。")
        self.offline.setVisible(live)
        self.offline.setEnabled(not self.busy)
        self.read_live.setText("重新读取现场" if live else "读取现场速度")
        self.read_live.setEnabled(not self.busy)
        self.close_btn.setEnabled(not self.busy)
        self.apply.setText("确认写入现场" if live else "模拟写入")
        self.restore.setText("恢复原始速度" if live else "模拟恢复原值")
        r = None if self.busy else self.device.reading
        for i in range(len(KEYS)):
            self.current[i].setText(str(r.raw[i]) if r else "—")
            self.velocities[i].setText(f"{r.raw[i]/self.k:.3f}" if r else "—")
            self.original[i].setText(str(r.original[i]) if r and r.original != r.raw else "—")
        enabled = bool(r and not r.blocked and not (live and self.config_warning))
        for w in [*self.edits, self.preset, self.clear]:
            w.setEnabled(enabled)
        self.restore.setEnabled(enabled and r.original != r.raw)
        if r and r.previous and not r.previous.matches(r.raw):
            self.backup.setText("设备值与上次记录不符，旧备份已禁用。下次确认写入将以本次读数为原值。")
        elif r and r.previous and not r.previous.verified:
            self.backup.setText("上次设置未完成核验。请核对当前四区读数和原始备份，再决定是否恢复。")
        elif live and r and r.previous:
            self.backup.setText("最近一次写入前备份    runs/zone_settings/"+r.previous.name)
        else:
            self.backup.setText("首次写入前保留四区原值。连续修改不会覆盖最初的恢复值。")
        self.preview()

    def preview(self):
        valid = self.edits[0].isEnabled() and not self.busy
        changes = 0
        errors = []
        r = self.device.reading if not self.busy else None
        for i, (cell, edit) in enumerate(zip(self.targets, self.edits)):
            text = edit.text().strip()
            try:
                hz = to_hz(text, self.k) if text and r else None
                changed = hz is not None and hz != r.raw[i]
                cell.setText(str(hz) if changed else "保持" if r else "—")
                cell.setStyleSheet("color:#1757bc;font-weight:bold" if changed else "color:#778ba3")
                changes += int(changed)
            except ValueError as exc:
                cell.setText("无效")
                cell.setStyleSheet("color:#aa3427")
                errors.append(f"{KEYS[i]}  {exc}")
        self.apply.setEnabled(valid and changes > 0 and not errors)
        self.plan.setStyleSheet("color:#ae3028" if errors else "color:#415c78")
        self.plan.setText(errors[0] if errors else
                          f"待修改 {changes} 项。留空保持原值。新设速度 ≤ {TRIAL_MM_S} mm/s，换算后须在 201–{TRIAL_HZ} Hz。"
                          "\n只设置分区参数，不启动电机，不修改点动寄存器 D500 或运行指令 D506。")

    def submit(self, restore):
        if self.busy or (self.device.live and self.config_warning):
            return
        try:
            change = self.device.plan([w.text() for w in self.edits], restore=restore)
        except (ValueError, RuntimeError) as exc:
            self.message(str(exc), True)
            return
        b = change.backup
        if self.device.live:
            title = "恢复现场原始速度" if restore else "写入现场分区速度"
            lines = [f"{IP}  /  站号 1    系数 {self.k:.6f} pulse/mm"]
            for name, key, old, new in zip(NAMES, KEYS, b.before, b.target):
                lines.append(f"{key}  {name}    {old} → {new} Hz  （约 {new/self.k:.3f} mm/s）"
                             if old != new else f"{key}  {name}    保持 {old} Hz")
            if any(v > TRIAL_HZ or v/self.k > TRIAL_MM_S for v in b.target):
                lines.append("\n注意：设置后仍有分区超过调试范围。不得据此启动调试运动。")
            if restore:
                lines.append("本次按备份的脉冲频率恢复，忽略输入框中的数值。")
            lines.append("\nD502 还会影响部分点动。请核对设备、行程和原值，确认已停稳，"
                         "现场有人可独立停车且无其他人操作。确定只写以上参数？")
            if not confirm(self, title, "\n".join(lines)):
                return
        self.run(lambda: self.device.apply(change), True)

    def run(self, operation, writing):
        self.busy = True
        self.display()
        self.message("正在复核静止状态、备份并逐项回读…" if writing else "正在只读获取现场速度…")
        def worker():
            try:
                operation()
                self.events.put((writing, ""))
            except Exception as exc:
                self.events.put((writing, str(exc) or type(exc).__name__))
        self.timer.start(40)
        Thread(target=worker, daemon=False).start()

    def poll(self):
        if self.events.empty():
            return
        writing, error = self.events.get()
        self.timer.stop()
        self.busy = False
        if error:
            self.device.reading = None
        self.clear_inputs()
        self.display()
        r = self.device.reading
        if error:
            self.message(error+"。请重新读取并核对参数。" if self.device.live else error, True)
        elif r.blocked or (self.device.live and self.config_warning):
            self.message("仅显示读数，禁止写入。"+(r.blocked or self.config_warning), True)
        elif not self.device.live:
            self.message("模拟写入并回读成功，未连接现场。")
        else:
            text = "四区写入结果已回读核对。" if writing else "现场读取完成，未写入。"
            if any(v > TRIAL_HZ or v/self.k > TRIAL_MM_S for v in r.raw):
                text += "当前仍有分区高于调试范围。"
            self.message(text+"请在两分钟内确认设置。运动前须另做只读预检。")

    def reject(self):
        if self.busy:
            self.message("正在处理设备请求，请等待结果。")
            return
        super().reject()
