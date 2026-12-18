"""User-initiated, read-only link test, separate from motion and monitoring."""
from queue import SimpleQueue
from threading import Event, Thread

from PySide6.QtCore import QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QDialog, QHeaderView, QVBoxLayout

from rail_studio.calibration_ui import action, add_row, label, line, table
from rail_studio.diagnostics import diagnose, DURATION, RECONNECTS
from rail_studio.plc_link import IP, PORT, READ_LIMIT_MS


class DiagnosticDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("PLC 通信诊断")
        self.setObjectName("window")
        self.resize(800, 520)
        self.stop = Event()
        self.events = SimpleQueue()
        self.busy = False
        self.items = []
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        body = QVBoxLayout(self)
        body.setContentsMargins(18, 16, 18, 16)
        body.setSpacing(12)
        line(body, label("通信诊断", "title"), None, label(f"{IP}:{PORT}    /    站号 1", "muted", False))
        body.addWidget(label(
            f"每轮读取与运动预检相同的 12 组数据，记录耗时最长的请求。检测约 {DURATION} 秒，通信失败后最多重连 {RECONNECTS} 次。"
            f"\n只读，不发运动指令。单轮超过 {READ_LIMIT_MS} ms 记为超限。诊断结束后仍需单独预检。", "info"))
        self.stats = label("请在设备静止、其他控制端停止操作时开始检测。", "title")
        body.addWidget(self.stats)
        self.table = table(["时间", "结果", "建连", "整轮读取", "重传字节", "最慢请求或失败原因"])
        self.table.horizontalHeaderItem(4).setToolTip("本机当前 TCP 连接累计重传字节，横线表示无法获取")
        header = self.table.horizontalHeader()
        for i in range(5):
            header.setSectionResizeMode(i, QHeaderView.ResizeToContents)
        body.addWidget(self.table, 1)
        self.status = label("出现超时或反复超限时，请暂停运动并排查链路。", "status")
        self.status.setMinimumHeight(48)
        body.addWidget(self.status)
        self.close_button = action("关闭", self.reject)
        self.run_button = action("开始只读检测", self.start, "primary")
        line(body, self.close_button, None, self.run_button)

    def start(self):
        if self.busy:
            return
        self.busy = True
        self.stop.clear()
        self.items.clear()
        self.table.setRowCount(0)
        self.run_button.setEnabled(False)
        self.close_button.setText("结束检测")
        self.stats.setText("正在连接 PLC…")
        self.status.setText("正在只读检测，通信中断时会尝试重新连接。")
        self.status.setStyleSheet("")

        def worker():
            try:
                self.events.put((diagnose(self.stop, self.events.put), ""))
            except Exception as exc:
                self.events.put((None, str(exc) or type(exc).__name__))

        self.timer.start(80)
        Thread(target=worker, daemon=False).start()

    def poll(self):
        while not self.events.empty():
            item = self.events.get()
            if isinstance(item, tuple):
                path, error = item
                self.busy = False
                self.timer.stop()
                self.run_button.setEnabled(True)
                self.run_button.setText("重新检测")
                self.close_button.setEnabled(True)
                self.close_button.setText("关闭")
                if error:
                    self.status.setText(error)
                    self.status.setStyleSheet("color:#ab3028")
                    return
                issues = any(r["status"] != "正常" for r in self.items)
                note = "已取消。" if self.stop.is_set() else "检测结束。"
                if issues:
                    note += "发现超限或通信失败。请检查网线、网卡地址、其他客户端与 PLC 负载。"
                else:
                    note += "本次检测不能代替运动预检。"
                self.status.setText(note + "\n记录已保存到 runs/" + path.name)
                self.status.setStyleSheet("color:#ab3028" if issues else "")
                return
            self.items.append(item)
            ms = item.get("read_ms")
            detail = item["error"] or f"{item['slow_read']}    {item['slow_ms']:.1f} ms"
            handshake = item.get("connect_ms")
            add_row(self.table, [item["time"][11:], item["status"],
                                 "—" if handshake is None else f"{handshake:.0f} ms",
                                 "—" if ms is None else f"{ms:.1f} ms",
                                 item.get("tcp_retrans_bytes","—"),detail],detail)
            if item["status"] != "正常":
                row = self.table.rowCount()-1
                self.table.item(row, 1).setForeground(QColor("#b52d3a" if item["error"] else "#a45213"))
                self.table.resizeRowToContents(row)
            self.table.scrollToBottom()
            readings = [r["read_ms"] for r in self.items if not r["error"]]
            slow = sum(ms > READ_LIMIT_MS for ms in readings)
            text = f"共 {len(self.items)} 轮    ·    超限 {slow}    ·    失败 {len(self.items)-len(readings)}"
            if readings:
                text += f"    ｜    平均 {sum(readings)/len(readings):.1f} ms    ·    最长 {max(readings):.1f} ms"
            self.stats.setText(text)

    def reject(self):
        if self.busy:
            self.stop.set()
            self.close_button.setEnabled(False)
            self.status.setText("等待当前读取结束…")
            return
        super().reject()
