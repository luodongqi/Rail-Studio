"""Contract for the optional S1/S4 PLC selector. Legacy sessions never access it."""
import secrets
import struct

from rail_studio.rail import read_words
from rail_studio.plc_link import READ_LIMIT_MS
from rail_studio.limits import PLC_MAX_HZ, PLC_CURVE_HZ

STATUS = 3100
REQUEST = 3120
MAGIC = (0x5331, 0x5334, 1)
READY, ARMED, SEEK, CURVE, STRAIGHT, FINISHED, FAULT = range(1, 8)
PHASE = {0:"未许可", READY:"就绪", ARMED:"待启动", SEEK:"寻找边界", CURVE:"弯道",
         STRAIGHT:"直线", FINISHED:"已停止", FAULT:"设备故障"}
SENSORS = {0:"—", 5:"S1 / X5", 6:"S4 / X6"}
FAULTS = {1:"请求或初始条件无效",2:"许可、方向或参数变化",3:"心跳超时",
          4:"边界输入冲突或准备期间触发",5:"边界重复触发",6:"直线计数保护触发",
          7:"结束后重复启动",8:"上电时存在残留请求"}


def fault_message(row):
    code=row['track_fault']
    return f"S1/S4 · {row['track_phase']} · {FAULTS.get(code,'请核对设备许可和任务状态')}（{code}）"


def gates(sign):
    """Return (curve entry, curve exit) for the wall-side carrier."""
    return (5, 6) if sign > 0 else (6, 5)


def words(value):
    return (value & 65535, value >> 16)


def read_status(sock):
    data = struct.unpack(">28H", read_words(sock, 13, 1, STATUS, 28))
    if data[:3] != MAGIC:
        raise RuntimeError("未检测到 S1/S4 双速 PLC 程序 v1。禁止启动，可切换原分区模式。")
    state = data[3]
    if state not in PHASE or data[10] not in SENSORS:
        raise RuntimeError("S1/S4 区段或传感器编号无效")
    return dict(track_state=state, track_phase=PHASE[state], track_token=data[4],
                track_reverse=data[5], straight_hz=data[6]+65536*data[7],
                curve_hz=data[8]+65536*data[9], track_sensor=data[10],
                track_events=data[11], track_fault=data[12], track_scan=data[13],
                straight_limit=data[14]+65536*data[15], curve_limit=data[16]+65536*data[17],
                straight_guard=data[18]+65536*data[19], track_request=data[20:28])


def require_ready(row):
    if (row['track_state'] != READY or row['track_fault'] or row['track_token']
            or any(row['track_request']) or row['track_events'] or row['track_sensor']):
        raise RuntimeError(fault_message(row))


def check_limits(row, task):
    if not (task.hz <= row['straight_limit'] <= PLC_MAX_HZ and
            task.curve_hz <= row['curve_limit'] <= PLC_CURVE_HZ and
            0 < row['straight_guard'] < 2**31):
        raise RuntimeError(f"双速请求超出设备许可或缺少直线保护距离。设备限值为直线 {row['straight_limit']} Hz、弯道 {row['curve_limit']} Hz")


class Selector:
    """Never write D506 or a field speed. Only stage a one-shot pair for the PLC."""
    def __init__(self, plc, task):
        self.plc, self.task = plc, task
        self.token = secrets.randbelow(32767)+1
        self.beat = 1
        self.armed = False
        self.mismatch = False
        self.enter, self.exit = gates(task.sign)
        self.previous = None

    def request(self):
        a = self.task
        return (*words(a.hz), *words(a.curve_hz), int(a.sign<0), self.token, self.beat, 1)

    def _write(self, addr, values):
        pdu = struct.pack(f">BHHB{len(values)}H",16,addr,len(values),2*len(values),*values)
        self.plc._exchange_write(pdu,pdu[:5])

    def check(self,row,states):
        a = self.task
        if row['track_fault'] or row['track_state'] not in states:
            raise RuntimeError(fault_message(row))
        check_limits(row,a)
        if (row['track_token'] != self.token or row['track_reverse'] != int(a.sign<0)
                or row['straight_hz'] != a.hz or row['curve_hz'] != a.curve_hz
                or row['track_request'] != self.request()):
            raise RuntimeError("S1/S4 任务号、方向、速度或心跳回读不符")

    def arm(self, row, stop):
        require_ready(row)
        if stop.is_set() or row['M500'] != int(self.task.sign<0):
            raise RuntimeError("已取消或准备方向不符")
        self._write(REQUEST,self.request())
        self.armed = True
        self.plc.sleep(.03)

    def observe(self,row):
        self.check(row,(SEEK,CURVE,STRAIGHT))
        state, sensor = row['track_state'],row['track_sensor']
        expected = {SEEK:0,CURVE:self.enter,STRAIGHT:self.exit}[state]
        if sensor != expected or row['X5'] and row['X6']:
            raise RuntimeError("S1/S4 输入冲突或方向与区段不符")
        count = row['track_events']
        if self.previous is not None:
            last_state,last_count = self.previous
            if (count-last_count)%32768 != int(state!=last_state) or (state==SEEK and last_state!=SEEK):
                raise RuntimeError("S1/S4 计数异常或区段跳变")
        elif count != int(state!=SEEK):
            raise RuntimeError("S1/S4 初始区段计数异常")
        changed = self.previous is None or state!=self.previous[0]
        self.previous = state,count
        command = row['D506']*self.task.sign
        if command not in (self.task.hz,self.task.curve_hz):
            raise RuntimeError("S1/S4 指令方向或频率异常")
        # D506 and the latched state are successive, not atomic reads.
        mismatch = command != (self.task.hz if state==STRAIGHT else self.task.curve_hz)
        if mismatch and (not changed or self.mismatch or state==SEEK):
            raise RuntimeError("区段切换后速度指令未跟随")
        self.mismatch = mismatch

    def heartbeat(self):
        self.beat = self.beat%32767+1
        self._write(REQUEST+6,(self.beat,))

    def release(self,row):
        self.check(row,(ARMED,FINISHED))
        if row['read_ms']>READ_LIMIT_MS:
            raise RuntimeError("通信超限，未清除双速请求")
        self._write(REQUEST,(0,)*8)
        self.plc.sleep(.03)
        self.armed = False
