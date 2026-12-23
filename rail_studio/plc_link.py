"""Timing and error context for the existing Modbus TCP requests. No retries."""
import socket
import struct
import sys
import time


IP = "192.168.1.5"
PORT = 502
READ_LIMIT_MS = 300
PREFLIGHT_READ_LIMIT_MS = 400
CONTROL_TIMEOUT = READ_LIMIT_MS / 1000
CONNECT_TIMEOUT = 1.6
# While the Qt session owns a temporary address, unplugging that interface
# must not silently redirect the next PLC connection through Wi-Fi.
temporary_source = None


class LinkError(ConnectionError):
    def __init__(self, kind, detail):
        self.kind = kind
        super().__init__(f"{kind} · {detail}")


class SlowRead(RuntimeError):
    """A complete poll exceeded the deadline without an observed interlock."""


def open_socket(timeout=CONTROL_TIMEOUT, *, source=None):
    try:
        source = source or temporary_source
        local = (source, 0) if source else None
        sock = socket.create_connection((IP, PORT), timeout=CONNECT_TIMEOUT, source_address=local)
    except TimeoutError as exc:
        raise LinkError("连接超时", f"{IP}:{PORT} 未在 {CONNECT_TIMEOUT*1000:g} ms 内建立 TCP 连接。") from exc
    except ConnectionRefusedError as exc:
        raise LinkError("连接被拒绝", f"请检查 PLC 的 Modbus TCP 服务和 {PORT} 端口。") from exc
    except OSError as exc:
        raise LinkError("连接失败", f"{IP}:{PORT}  {exc}") from exc
    try:
        # Only the handshake has a longer deadline. Do not extend control I/O.
        sock.settimeout(timeout)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        return sock
    except Exception:
        sock.close()
        raise


def tcp_counters(sock):
    """Optional socket-local Windows TCP_INFO_v0 counters. Diagnostic use only."""
    if sys.platform != "win32" or not hasattr(sock, "fileno"):
        return {}
    import ctypes as c
    try:
        buf = c.create_string_buffer(88)
        length = c.c_ulong()
        # Windows SDK mstcpip.h: SIO_TCP_INFO = _WSAIORW(IOC_VENDOR, 39).
        result = c.windll.ws2_32.WSAIoctl(
            c.c_size_t(sock.fileno()), c.c_ulong(0xD8000027), c.byref(c.c_ulong(0)), 4,
            buf, len(buf), c.byref(length), None, None)
        if result or length.value != len(buf):
            return {}
        data = struct.unpack("<IIQB3x7I2Q5IB3x", buf.raw)
        return dict(tcp_retrans_bytes=data[14], tcp_timeouts=data[17], syn_retries=data[18])
    except (AttributeError, OSError, ValueError, TypeError):
        return {}


class ReadCycle:
    """One poll. Track the slowest individual request without extra device I/O."""
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.slowest = ""
        self.ms = 0.
        self.received = {}

    def read(self, name, request, *args):
        start = self.clock()
        try:
            value = request(*args)
        except TimeoutError as exc:
            elapsed = (self.clock()-start)*1000
            raise LinkError("读取超时", f"TCP 已建立，读取 {name} 耗时 {elapsed:.0f} ms，未收到完整应答。") from exc
        except OSError as exc:
            raise LinkError("读取中断", f"{name}  {exc}") from exc
        except ValueError as exc:
            raise LinkError("应答异常", f"{name}  {exc}") from exc
        end = self.clock()
        self.received[name] = end
        elapsed = (end-start)*1000
        if elapsed > self.ms:
            self.slowest, self.ms = name, elapsed
        return value


def read_limit_ms(row):
    return PREFLIGHT_READ_LIMIT_MS if row.get("phase") == "预检" else READ_LIMIT_MS


def delay_reason(row):
    detail = f"读取一轮 {row['read_ms']:.1f} ms，超过 {read_limit_ms(row)} ms"
    if row.get("slow_read"):
        detail += f"（最慢 {row['slow_read']} 用时 {row['slow_ms']:.1f} ms）"
    return detail
