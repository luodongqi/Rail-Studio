"""Explicit network setup for the Qt desktop."""
from queue import SimpleQueue
from threading import Thread

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QComboBox, QDialog, QVBoxLayout

from rail_studio.calibration_ui import action, label, line
from rail_studio.network import ISSUES, adapters
from rail_studio.plc_link import IP, PORT


class NetworkDialog(QDialog):
    def __init__(self, parent, session):
        super().__init__(parent)
        self.session = session
        self.reading = None
        self.changed = False
        self.busy = False
        self.results = SimpleQueue()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.setWindowTitle("导轨网络")
        self.setObjectName("window")
        self.resize(570, 340)
        body = QVBoxLayout(self)
        body.setContentsMargins(20, 18, 20, 18)
        body.setSpacing(12)
        line(body, label("有线网卡", "title"), None, label(f"{IP}:{PORT}    /    站号 1", "muted", False))
        self.cards = QComboBox()
        self.cards.currentIndexChanged.connect(self.describe)
        self.refresh = action("刷新", self.scan)
        line(body, self.cards, self.refresh).setStretch(0, 1)
        self.detail = label("", "muted")
        body.addWidget(self.detail)
        body.addWidget(label(
            "请确认导轨已停稳、网线直连，其他控制端已停止操作。验证只读 PLC 寄存器，不能代替运动预检。"
            "临时配置在验证失败或退出软件时移除。", "info"))
        self.status = label("", "status")
        body.addWidget(self.status, 1)
        self.close_button = action("关闭", self.reject)
        self.restore = action("移除临时配置", self.remove)
        self.run = action("自动配置并验证", self.verify, "primary")
        line(body, self.close_button, None, self.restore, self.run)
        self.describe()
        self.scan()

    def scan(self):
        self.reading = None
        self.cards.clear()
        self.start("scan", "正在查找已连接的物理以太网卡…", adapters)

    def describe(self):
        temp = self.session.temporary
        card = self.cards.currentData()
        self.restore.setVisible(bool(temp))
        self.run.setEnabled(bool(self.cards.count()) and not (card and card.issue and not temp))
        self.run.setText("只读验证通信" if card and card.source and not temp else "自动配置并验证")
        self.cards.setEnabled(bool(self.cards.count()))
        self.detail.setText(f"{card.speed}    ·    IPv4  {card.addresses or '尚未分配'}" if card else "")
        if not self.cards.count():
            note = "未发现已连接的有线网卡。请检查网线、拓展坞和网卡驱动后刷新。"
        elif temp:
            note = f"上次使用 {temp.card.name}。优先复核已有连接，换口时自动释放本次临时配置。"
        elif not card:
            note = "按当前接线尝试直连网口，仅为导轨添加临时 /32 路由，保留其他设备和 DHCP 配置。"
        elif card.issue:
            note = ISSUES[card.issue]
        elif card.source:
            note = f"将通过 {card.source} 验证通信，保留现有网络配置。"
        else:
            note = "临时添加导轨专用路由。需要地址时从 192.168.1.99 至 .95 尝试，不设置网关或 DNS。"
        self.status.setStyleSheet("")
        self.status.setText(note)

    def verify(self):
        card = self.cards.currentData()
        if self.cards.count() and not self.busy:
            self.changed = True
            self.reading = None
            self.start("verify", "正在核对路由并只读验证…" if card and card.source and not self.session.temporary else
                       "请在 Windows 提示时授予管理员权限。正在检测地址冲突并验证通信…",
                       lambda: self.session.verify(card))

    def remove(self):
        self.changed = True
        self.reading = None
        self.start("restore", "正在移除临时配置…", self.session.restore)

    def start(self, job, note, operation):
        self.busy = True
        for w in (self.cards, self.refresh, self.run, self.restore, self.close_button):
            w.setEnabled(False)
        self.status.setStyleSheet("")
        self.status.setText(note)

        def worker():
            try:
                self.results.put((job, operation(), ""))
            except Exception as exc:
                self.results.put((job, None, str(exc) or type(exc).__name__))

        self.timer.start(80)
        Thread(target=worker, daemon=False).start()

    def poll(self):
        if self.results.empty():
            return
        self.timer.stop()
        self.busy = False
        job, result, error = self.results.get()
        for w in (self.refresh, self.restore, self.close_button):
            w.setEnabled(True)
        if error:
            self.describe()
            self.status.setStyleSheet("color:#ab3028")
            self.status.setText(error)
        elif job == "scan":
            if result:
                self.cards.addItem("自动识别直连导轨的网口", None)
            for card in result:
                self.cards.addItem(f"{card.name}    ·    {card.description}", card)
            self.describe()
        elif job == "restore":
            self.describe()
            self.scan()
        else:
            card, self.reading = result
            self.describe()
            self.detail.setText(f"{card.name}    ·    {card.speed}    ·    {card.source}")
            self.status.setStyleSheet("color:#007764")
            mode = "临时配置，退出软件时移除" if self.session.temporary else "沿用现有配置"
            self.status.setText(f"站号 1 完整读取成功    ·    {self.reading['read_ms']:.1f} ms\n"
                                f"{card.source} → {IP}    ·    {mode}。运动前请重新检查设备。")

    def reject(self):
        if not self.busy:
            super().reject()
