"""Explicit, bounded, read-only PLC timing test. Never issues a preflight token."""
import csv
import time
from datetime import datetime

from rail_studio.console_rail import ROOT, single_writer
from rail_studio.original_control import connect
from rail_studio.plc_link import LinkError, READ_LIMIT_MS, tcp_counters


DURATION = 10
RECONNECTS = 3


def diagnose(stop, notify, root=ROOT):
    """Only a diagnostic can reconnect. Discard the old socket on a failed read."""
    with single_writer(root):
        path = root / datetime.now().strftime("diagnostic_%Y%m%d_%H%M%S_%f.csv")
        with path.open("x", encoding="utf-8-sig", newline="") as stream:
            columns = ("time", "status", "read_ms", "slow_read", "slow_ms", "error",
                       "connection", "connect_ms", "tcp_retrans_bytes", "tcp_timeouts", "syn_retries")
            writer = csv.DictWriter(stream, columns)
            writer.writeheader()
            deadline = time.monotonic() + DURATION
            retries = 0
            device = None
            try:
                while not stop.is_set() and time.monotonic() < deadline:
                    start = time.monotonic()
                    item = dict(time=datetime.now().isoformat(timespec="milliseconds"), error="",connection=retries+1)
                    try:
                        if device is None:
                            try:
                                device = connect()
                            finally:
                                item["connect_ms"] = round((time.monotonic()-start)*1000, 2)
                        row = device.sample()
                        item.update(tcp_counters(device.s))
                        item.update(status="超限" if row["read_ms"] > READ_LIMIT_MS else "正常",
                                    read_ms=row["read_ms"], slow_read=row["slow_read"], slow_ms=row["slow_ms"])
                    except LinkError as exc:
                        item.update(status=exc.kind, error=str(exc))
                        if device is not None:
                            item.update(tcp_counters(device.s))
                            device.s.close()
                            device = None
                    writer.writerow(item)
                    notify(item)
                    if item["error"]:
                        if retries >= RECONNECTS:
                            break
                        retries += 1
                        stop.wait(.8)
                    else:
                        stop.wait(max(0, .1-(time.monotonic()-start)))
            finally:
                if device is not None:
                    device.s.close()
    return path
