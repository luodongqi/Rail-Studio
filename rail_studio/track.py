"""RailStart v2. Only the selected PLC mode accesses this register block."""
import secrets
import struct

from rail_studio.rail import read_words
from rail_studio.plc_link import READ_LIMIT_MS
from rail_studio.limits import PLC_MAX_HZ, NOMINAL

STATUS = 1500
REQUEST = 1520
START = REQUEST + 8
MAGIC = (21075, 17747, 2)
CURVE_MAX_MM_S = 100
CURVE_MAX_HZ = int(CURVE_MAX_MM_S * NOMINAL)
READY, ARMED, CURVE, STRAIGHT, FINISHED, FAULT = 1, 2, 4, 5, 6, 7
PHASE = {READY:"就绪", ARMED:"待启动", CURVE:"弯道", STRAIGHT:"直线", FINISHED:"已停止", FAULT:"故障"}
SENSORS = {0:"起点", 3:"S3 / X3", 4:"S2 / X4", 5:"S1 / X5", 6:"S4 / X6"}
FAULTS = {1:"请求或初始条件无效", 2:"联锁、运行状态或参数变化", 3:"心跳超时",
          4:"起点变化或传感器冲突", 6:"直线行程或方向异常", 7:"结束后异常启动", 8:"上电残留请求"}


def fault_message(row):
    code = row['track_fault']
    return f"起点选档 · {row['track_phase']} · {FAULTS.get(code,'请核对设备许可和任务状态')}（{code}）"


def gates(sign):
    return (5, 6) if sign > 0 else (6, 5)


def words(value):
    return value & 65535, value >> 16


def read_status(sock):
    data = struct.unpack(">30H", read_words(sock, 13, 1, STATUS, 30))
    if data[:3] != MAGIC:
        raise RuntimeError("未检测到 RailStart v2，禁止选档启动。原厂 PLC 请手动选择原厂模式。")
    state = data[3]
    if state not in PHASE or data[10] not in SENSORS:
        raise RuntimeError("起点选档状态或传感器编号无效")
    return dict(track_state=state, track_phase=PHASE[state], track_token=data[4],
                track_reverse=data[5], straight_hz=data[6]+65536*data[7],
                curve_hz=data[8]+65536*data[9], track_sensor=data[10],
                track_events=data[11], track_fault=data[12], track_scan=data[13],
                straight_limit=data[14]+65536*data[15], curve_limit=data[16]+65536*data[17],
                straight_guard=data[18]+65536*data[19], track_request=data[20:29],
                start_gear=data[29])


def require_ready(row):
    if (row['track_state'] != READY or row['track_fault'] or row['track_token']
            or any(row['track_request']) or row['track_events'] or row['track_sensor'] or row['start_gear']):
        raise RuntimeError(fault_message(row))


def check_limits(row, task):
    if not (task.hz <= row['straight_limit'] <= PLC_MAX_HZ and
            task.curve_hz <= row['curve_limit'] <= CURVE_MAX_HZ and
            0 < row['straight_guard'] <= 190339):
        raise RuntimeError("双速请求超出设备许可或直线保护距离无效")


class Selector:
    """Stage a pair and a gear, verify the echo, then commit the token once."""
    def __init__(self, plc, task):
        self.plc, self.task = plc, task
        self.token = secrets.randbelow(32767)+1
        self.beat = 1
        self.armed = False
        self.go = 0
        self.mismatch = False
        self.enter, self.exit = gates(task.sign)
        self.previous = None

    def request(self):
        a = self.task
        return (*words(a.hz), *words(a.curve_hz), int(a.sign<0), self.token, self.beat,
                a.start_gear, self.go)

    def _write(self, addr, values):
        pdu = struct.pack(f">BHHB{len(values)}H",16,addr,len(values),2*len(values),*values)
        return self.plc._exchange_write(pdu,pdu[:5])

    def check(self,row,states):
        a = self.task
        if row['track_fault'] or row['track_state'] not in states:
            raise RuntimeError(fault_message(row))
        check_limits(row,a)
        if (row['track_token'] != self.token or row['track_reverse'] != int(a.sign<0)
                or row['straight_hz'] != a.hz or row['curve_hz'] != a.curve_hz
                or row['start_gear'] != a.start_gear or row['track_request'] != self.request()):
            raise RuntimeError("起点选档任务号、起步档、方向、速度或心跳回读不符")

    def arm(self, row, stop):
        require_ready(row)
        if stop.is_set() or row['M500'] != int(self.task.sign<0):
            raise RuntimeError("已取消或准备方向不符")
        self._write(REQUEST,self.request())
        self.armed = True
        self.plc.sleep(.03)

    def commit(self, row, stop):
        self.check(row, (ARMED,))
        if self.go or not self.armed or stop.is_set():
            raise RuntimeError("取消或重复启动")
        self.go = self.token
        return self._write(START,(self.go,))

    def observe(self,row):
        self.check(row,(CURVE,STRAIGHT))
        state, sensor, count = row['track_state'], row['track_sensor'], row['track_events']
        expected = STRAIGHT if self.task.start_gear == 2 else CURVE
        if sensor:
            expected = CURVE if sensor == self.enter else STRAIGHT
        if state != expected or row['X5'] and row['X6']:
            raise RuntimeError("输入冲突或方向与区段不符")
        previous = self.previous
        delta = (count - (previous[2] if previous else 0)) % 32768
        if delta > 1 or (not delta and (sensor != (previous[1] if previous else 0))):
            raise RuntimeError("传感器计数或区段跳变")
        self.previous = state, sensor, count
        command = row['D506']*self.task.sign
        if command not in (self.task.hz,self.task.curve_hz):
            raise RuntimeError("起点选档指令方向或频率异常")
        # D506 precedes the latched status. Allow one split read on a real edge.
        mismatch = command != (self.task.hz if state==STRAIGHT else self.task.curve_hz)
        if mismatch and (not delta or self.mismatch):
            raise RuntimeError("起步或区段切换后速度指令未跟随")
        self.mismatch = mismatch

    def heartbeat(self):
        self.beat = self.beat%32767+1
        self._write(REQUEST+6,(self.beat,))

    def release(self,row):
        self.check(row,(ARMED,FINISHED))
        if row['read_ms']>READ_LIMIT_MS:
            raise RuntimeError("通信超限，未清除双速请求")
        self._write(REQUEST,(0,)*9)
        self.plc.sleep(.03)
        self.armed = False
