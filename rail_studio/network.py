"""Explicit wired discovery and temporary, per-PLC Windows routing."""
import base64
import json
import os
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4

from rail_studio import plc_link
from rail_studio.console_rail import ROOT, single_writer
from rail_studio.original_control import PLC


ISSUES = {
    "ipv4": "此接口未连接 IPv4，请检查网卡设置后刷新。",
    "local": "本机占用了 PLC 地址，请先解决地址冲突。",
    "route": "已有指向导轨的专用路由，请检查其网口，自动配置不会覆盖其他路由。",
    "occupied": "该接口已有其他网络地址或默认网关，请选择导轨专用网口或手动配置。",
    "dad": "此接口未启用重复地址检测，无法自动分配地址。",
}
ERRORS = {
    20: "未获得管理员授权，请重试或手动设置网卡。",
    21: "网卡或路由已变化，请刷新后重试。",
    22: "Windows 无法添加临时地址，请检查网卡和管理员权限。",
    23: "等待地址生效超时，请检查网线和网卡状态。",
    24: "未能确认移除临时网络配置，请检查网卡，必要时重启电脑。",
    25: "候选地址 192.168.1.99 至 .95 均已占用，请手动配置。",
    26: "所有候选网口均未通过导轨只读验证。",
}


@dataclass(frozen=True)
class Adapter:
    guid: str
    index: int
    name: str
    description: str
    speed: str
    addresses: str
    source: str
    issue: str
    has_ip: bool = False
    pinned: bool = False


def powershell():
    if os.name != "nt":
        raise RuntimeError("自动配置仅支持 Windows。")
    return str(Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe")


def script(args=""):
    body = Path(__file__).with_suffix(".ps1").read_text(encoding="utf-8")
    return base64.b64encode(f"& {{\n{body}\n}} {args}".encode("utf-16le")).decode("ascii")


def adapters():
    result = subprocess.run(
        [powershell(), "-NoProfile", "-NonInteractive", "-EncodedCommand", script()],
        capture_output=True, timeout=40, creationflags=subprocess.CREATE_NO_WINDOW,
    )
    if result.returncode:
        raise RuntimeError("读取网卡失败，请检查 Windows PowerShell 和网络服务。")
    return [Adapter(**item) for item in json.loads(result.stdout.decode("utf-8-sig"))]


class TemporaryLink:
    """The elevated helper owns its address context. No persistent configuration file."""

    def __init__(self, card):
        import _winapi as win
        self.card = None
        name = "RailStudio" + uuid4().hex
        encoded = script(f"-Adapter {UUID(card.guid) if card else UUID(int=0)} -Session {name} -OwnerId {os.getpid()}")
        command = (
            "$ErrorActionPreference='Stop'; try { "
            "$p=Start-Process -FilePath ($PSHOME+'\\powershell.exe') -Verb RunAs "
            f"-WindowStyle Hidden -PassThru -ArgumentList '-NoProfile -NonInteractive -EncodedCommand {encoded}'; "
            "$p.WaitForExit(); exit $p.ExitCode } catch { exit 20 }"
        )
        self.stop = win.CreateEventW(0, True, False, name + "Stop")
        self.ready = win.CreateEventW(0, False, False, name + "Ready")
        self.retry = win.CreateEventW(0, False, False, name + "Retry")
        try:
            self.process = subprocess.Popen(
                [powershell(), "-NoProfile", "-NonInteractive", "-Command", command],
                cwd=os.environ["SystemRoot"], creationflags=subprocess.CREATE_NO_WINDOW,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        except Exception:
            self.release()
            raise

    def wait(self, retry=False):
        import _winapi as win
        if retry:
            win.SetEvent(self.retry)
        deadline = time.monotonic() + 120
        while win.WaitForSingleObject(self.ready, 200) == win.WAIT_TIMEOUT:
            code = self.process.poll()
            if code is not None:
                raise RuntimeError(ERRORS.get(code, f"网络助手退出（{code}），请检查系统策略。"))
            if time.monotonic() >= deadline:
                raise RuntimeError("网络配置超时，请刷新并检查网卡状态。")

    def release(self):
        import _winapi as win
        for event in (self.ready, self.retry, self.stop):
            win.CloseHandle(event)

    def close(self):
        import _winapi as win
        running = self.process.poll() is None
        win.SetEvent(self.stop)
        try:
            code = self.process.wait(timeout=20)
        except subprocess.TimeoutExpired:
            raise RuntimeError(ERRORS[24]) from None
        finally:
            self.release()
        if code == 24 or (running and self.card and code):
            raise RuntimeError(ERRORS[24])


def wired_candidates(cards, selected=None):
    if selected:
        cards = [c for c in cards if c.guid == selected.guid]
    if not cards:
        raise RuntimeError("没有在线的有线网卡，请检查连接并刷新。")
    eligible = [c for c in cards if not c.issue]
    if not eligible:
        raise RuntimeError(ISSUES[cards[0].issue])
    return eligible


def read_link(card):
    with plc_link.open_socket(source=card.source) as sock:
        return PLC(sock).sample()


class NetworkSession:
    def __init__(self):
        self.temporary = None

    def verify(self, card=None):
        """Auto mode uses live GUIDs, never a previously cached interface index."""
        with single_writer(ROOT):
            if self.temporary:
                last = self.temporary.card
                current = next((c for c in adapters() if c.guid == last.guid
                                and c.source == last.source and not c.issue), None)
                if current and (not card or current.guid == card.guid):
                    try:
                        return current, read_link(current)
                    except (OSError, ValueError, RuntimeError):
                        pass  # Same interface, but the cable or peer may have changed.
                self._remove()
            plc_link.temporary_source = None
            candidates = wired_candidates(adapters(), card)
            for current in candidates:
                if current.source:
                    row = read_link(current)
                    plc_link.temporary_source = current.source
                    return current, row

            link = TemporaryLink(card)
            errors = []
            try:
                while True:
                    link.wait(retry=bool(errors))
                    current = next((c for c in adapters() if c.source and not c.issue), None)
                    if not current or not any(c.guid == current.guid for c in candidates):
                        raise RuntimeError(ERRORS[21])
                    try:
                        row = read_link(current)
                    except (OSError, ValueError, RuntimeError) as exc:
                        errors.append(f"{current.name}：{exc}")
                        continue
                    link.card = current
                    self.temporary = link
                    plc_link.temporary_source = current.source
                    return current, row
            except Exception as exc:
                link.close()
                raise RuntimeError("；".join([*errors, str(exc)])) from exc

    def _remove(self):
        link, self.temporary = self.temporary, None
        plc_link.temporary_source = None
        link.close()

    def restore(self):
        if self.temporary:
            with single_writer(ROOT):
                self._remove()
