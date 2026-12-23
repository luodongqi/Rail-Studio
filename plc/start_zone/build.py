"""Build a new offline ES3 project from the exact OEM source. Never update vendor/."""
from hashlib import sha256
from pathlib import Path
import shutil
import struct
import sys
import zlib

HERE = Path(__file__).resolve().parent
OEM = HERE.parents[1] / "vendor" / "PLC"
BASE = "e004bfd6d3d7dc04e4841e771bc49f70fbabe0fdf2ea74a099a957a448866fe0"

# ISPSoft ST local symbols, with explicit hardware addresses.
SYMBOLS = {
    "BOOL": """
FirstCycle SM402 AxisBusy SM460 ServoAlarm X1 EStop X2 AtA X3 AtB X4 AtLeft X5 AtRight X6
HomeKey M10 PanelRun M11 PauseKey M12 PanelStop M13 InMotion M21 JogPlus M50 JogMinus M51
Direction M500 Shuttle M501 LegacyRun M1500 SkipLegacyZones M1501 RsWatch M1502
BeatExpired M1503 HoldManual M1504 WasPanelRun M1505 ServiceReset M1515 WasReset M1506
RsEmpty M1507 RsIdle M1508 RsBlocked M1509 ResetPending M1510""",
    "INT": """
ScanCounter SR408 MotorRpm D1000 RsId D1500 RsSignature D1501 RsVersion D1502 RsState D1503
RsToken D1504 RsDir D1505 RsSensor D1510 RsCount D1511 RsError D1512 RsScan D1513
ReqDir D1524 ReqId D1525 ReqBeat D1526 ReqGear D1527 ReqGo D1528 RsGear D1529
LastBeat D1530 StartPins D1531 RsPins D1532 LastPins D1533 RsReverse D1534 LastGo D1535""",
    "DINT": """
HomeStep D200 AutoStep D202 CmdHz D506 AxisPos SR460 RsFast D1506 RsSlow D1508
RsStraightLimit D1514 RsCurveLimit D1516 RsGuard D1518 ReqFast D1520 ReqSlow D1522
StartPosition D1536 FastOrigin D1538 RsTravel D1540""",
}


def variables():
    for kind, names in SYMBOLS.items():
        fields = iter(names.split())
        for name, address in zip(fields, fields, strict=True):
            yield f"{{\n{name} : {kind} :=  [@{address}@] {{VAR}}\n(*\n\n*)\n}}\n"


def node(kind, body=""):
    return f"[LD_NODE]\nTYPE={kind}\n{body}[END_LD_NODE]\n"


def bit(kind, name):
    return node(kind, f"DEV_NAME={name}\n")


def network(number, contact, output):
    return (f"<NETWORK_START>\n<PROPERTIES_START>\nNET_ID={number}\nNET_LABEL=\n"
            "NET_ACTIVE=TRUE\nNET_BOOKMARK=FALSE\nNET_MODIFY=FALSE\nNET_FOLD=FALSE\n"
            "(*\n\n*)\n<PROPERTIES_END>\n<ROOTLINK_START>\n" + bit(1, contact) +
            "<ROOTLINK_END>\n<OUTLINK_START>\n" + output + "<OUTLINK_END>\n<NETWORK_END>\n")


def integrate(source):
    source = source.replace("Prj_Title=\n", "Prj_Title=RailStart v2\n")
    # Reuse the OEM ST program header; execute in the existing cyclic task.
    template = source.split("<POU>\nP_Name=速度计算\n")[1]
    code = (HERE / "RailStart.st").read_text(encoding="utf8").strip()
    program = ("<POU>\nP_Name=RailStart\n" + template.split("<VAR>\n")[0]
               + "<VAR>\n" + "".join(variables()) + "</VAR>\n</LOCAL_VAR>\n"
               "<BOOKMARK_MAP>\n</BOOKMARK_MAP>\n<IL_ST_CODE>\n" + code +
               "\n</IL_ST_CODE>\n</POU>\n")
    source = source.replace("T_PName=急停\n", "T_PName=RailStart\nT_PName=急停\n")
    source = source.replace("</ProgramFolder>", "<FolderContent>\nContentType=0\n"
                            "ContentName=RailStart\nContentPath=\n</FolderContent>\n</ProgramFolder>")
    # Keep the rising edge contact on the panel path. In remote mode prevent
    # the four original zone branches from overwriting the signed command.
    before, auto = source.split("<POU>\nP_Name=自动\n")
    for name in ("点动", "复位"):
        start = before.index("<POU>\nP_Name=" + name + "\n")
        pos = before.index(bit(2, "M21"), start)
        before = before[:pos] + bit(2, "M1504") + before[pos:]
    auto, rest = auto.split("</POU>\n", 1)
    auto = auto.replace(bit(3, "M11"), bit(3, "M1500"))
    auto = auto.replace(bit(2, "M501"), bit(2, "M1501"))
    # T60 is a non-accumulating TMR, four 100 ms units. Any new beat
    # drops its input for a scan. Publish the contact for the next scan.
    timer = (node(11, "<VAR_NODE_S>\nVAR_NAME=T60\nVAR_NAME=4\n<VAR_NODE_E>\n")
             + node(9, "SYMB=TMR\nDEV_NAME=\nAPI_NUM=14\n") + node(12) + node(7))
    auto += network(4, "M1502", timer) + network(5, "T60", bit(13, "M1503"))
    return before + program + "<POU>\nP_Name=自动\n" + auto + "</POU>\n" + rest


def build(destination):
    data = (OEM / "Untitled0.isp").read_bytes()
    if sha256(data).hexdigest() != BASE:
        raise ValueError("原厂工程已变化，需重新核对接口与任务顺序")
    offset = struct.unpack_from("<I", data, 152)[0]
    old = zlib.decompress(data[offset+6:], -15).decode("cp936")
    text = integrate(old.replace("\r\n", "\n"))
    raw = text.replace("\n", "\r\n").encode("cp936")
    compressor = zlib.compressobj(9, zlib.DEFLATED, -15)
    block = struct.pack("<HI", 8, zlib.crc32(raw)) + compressor.compress(raw) + compressor.flush()
    header = bytearray(data[:offset])
    struct.pack_into("<I", header, 124, len(raw))
    struct.pack_into("<I", header, 148, len(block))
    destination = destination.resolve()
    if destination.is_relative_to(OEM.parent):
        raise ValueError("禁止在 vendor 中创建输出")
    destination.mkdir(parents=True, exist_ok=False)
    for path in OEM.glob("Untitled0.*"):
        if path.suffix != ".isp":
            shutil.copy2(path, destination / path.name)
    (destination / "Untitled0.isp").write_bytes(header + block)


if __name__ == "__main__":
    build(Path(sys.argv[1]))
