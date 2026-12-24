"""Single-use, local handoff between the UXR speed worker and Rail Studio."""
import hashlib
import json
import math
import os
import shutil
import time
from pathlib import Path
from uuid import UUID, uuid4

from rail_studio.calibration import write_json

PROTOCOL = 'uxr_rail_v1'
LOG_FILES = ('samples.csv', 'events.csv', 'trial.json', 'meta.json', 'index.html')


class JointError(RuntimeError):
    """No motion start is permitted when the handoff fails."""


def _read(path):
    value = json.loads(path.read_text(encoding='utf-8-sig'))
    if not isinstance(value, dict):
        raise JointError('联合会话文件格式错误。')
    return value


def _now_ms():
    return time.time_ns() // 1_000_000


def _number(data, key):
    value = data.get(key)
    if type(value) not in (int, float) or not math.isfinite(value):
        raise JointError(f'缺少有效的采集信息 {key}。')
    return value


def _snapshot(box):
    # Older MATLAB workers can briefly remove or lock the name on replacement.
    # Keep this short even at the final PLC check. Never reuse a previous state.
    for attempt in range(3):
        try:
            state = _read(box / 'scope.json')
            break
        except (FileNotFoundError, PermissionError) as exc:
            if attempt == 2:
                raise JointError('无法读取 MATLAB 联合采集状态（scope.json），请检查采集端。') from exc
            time.sleep(.005)
        except (OSError, ValueError) as exc:
            raise JointError(f'MATLAB 联合采集状态读取失败：{exc}') from exc
    if (state.get('protocol') != PROTOCOL or state.get('session_id') != box.name
            or state.get('transport') != 'tcpclient'):
        raise JointError('MATLAB 会话不匹配或不是实机采集。')
    return state


def _fresh(state, limit_s):
    return 0 <= _now_ms() - _number(state, 'updated_ms') <= limit_s * 1000


def find_ready():
    """Discover only current, unclaimed offers. Never guess by folder order."""
    override = os.getenv('THZ_JOINT_DIR')
    root = Path(override) if override else Path(os.environ['LOCALAPPDATA']) / 'THzISAC' / 'joint-v1'
    matches = []
    for file in root.glob('*/scope.json'):
        box = file.parent
        try:
            if str(UUID(box.name)) != box.name or (box / 'start.json').exists():
                continue
            state = _snapshot(box)
            if state.get('state') == 'ready' and state.get('request_id') == '' and _fresh(state, 4):
                matches.append((box, state))
        except (ValueError, OSError, JointError):
            continue
    if not matches:
        raise JointError('未找到就绪的测速会话。请在本机 MATLAB 选择「测速采集」并点击「等待联合实验」，等到就绪。')
    if len(matches) != 1:
        raise JointError('有多个 MATLAB 会话正在等待，请只保留本次测速会话。')
    return JointCapture(*matches[0])


class JointCapture:
    def __init__(self, box, state):
        self.box = box
        self.request_id = uuid4().hex
        self.interval = _number(state, 'interval_s')
        self.capacity = _number(state, 'max_segments')
        self.duration = _number(state, 'duration_s')
        self.shots = _number(state, 'shot_count')
        if (self.interval <= 0 or type(self.capacity) is not int or
                self.capacity <= math.ceil(1 / self.interval - 1e-9) + 1):
            raise JointError('采集窗口过短，请在 MATLAB 预留约 1 秒的静止段和后续运动时间。')
        self.cancel_file = Path(state['cancel_file'])
        if not self.cancel_file.is_absolute() or self.cancel_file.exists():
            raise JointError('MATLAB 会话已取消或取消标记无效。')
        self.initial = Path(state['output_dir'])
        if not self.initial.is_absolute() or not self.initial.name.startswith('uxr_'):
            raise JointError('MATLAB 会话目录无效。')
        self._verify_session(self.initial)
        self.sent_ms = None
        self.accepted = None

    def _verify_session(self, folder):
        s = _read(folder / 'session.json')
        if (s.get('session_id') != self.box.name or s.get('capture_strategy') != 'continuous_segmented_speed_v1'
                or s.get('protocol_test') is not False or Path(s['output_dir']) != folder):
            raise JointError('采集目录与本次实机测速会话不符。')

    def describe(self, seconds):
        warning = ''
        if self.duration < 1 + seconds + 2:
            warning = '采集跨度可能不足以覆盖启动和制动，建议延长 MATLAB 计划。\n'
        return (f'联合实验 · MATLAB {self.box.name[:8]} · {self.shots} 份 / {self.duration:g} s\n'
                f'{self.initial.parent}\n先启动采集，确认约 1 秒静止段后自动执行本次运动。\n'
                f'{warning}结束采集不会停止导轨，停车请使用导轨端。\n\n')

    def prepare(self, stop, notify, checked_at):
        """Called once under the same controller lock as the subsequent trial."""
        self.deadline = min(checked_at + 120, time.monotonic() + max(15, 3 * self.interval + 5))
        self._check_stop(stop)
        ready = _snapshot(self.box)
        if (self.sent_ms is not None or ready.get('state') != 'ready' or ready.get('request_id') != ''
                or ready.get('output_dir') != str(self.initial) or not _fresh(ready, 4)
                or ready.get('duration_s') != self.duration or ready.get('shot_count') != self.shots):
            raise JointError('MATLAB 已离开等待状态或已超时，请重新核对。')
        command = self.box / 'start.json'
        if command.exists():
            raise JointError('本会话已提交过启动请求，不重复启动。')
        self._check_stop(stop)
        request = dict(protocol=PROTOCOL, session_id=self.box.name,
                       request_id=self.request_id, sent_ms=_now_ms())
        # Local Windows rename is atomic and refuses an existing destination.
        staged = self.box / (self.request_id + '.tmp')
        write_json(staged, request)
        staged.rename(command)
        self.sent_ms = request['sent_ms']
        notify({'joint': '已通知 MATLAB，等待示波器实际采到约 1 秒的分段数据。'})
        while True:
            self._check_stop(stop)
            state = _snapshot(self.box)
            if state.get('state') == 'acquiring':
                if self._active(state):
                    self._check_stop(stop)
                    notify({'joint': '已确认示波器在采集，开始导轨启动复核。'})
                    return
            elif state.get('state') not in ('ready', 'starting'):
                raise JointError('示波器已停止或启动失败，未启动导轨。')
            elif state['state'] == 'starting' and state.get('request_id') != self.request_id:
                raise JointError('启动应答不属于本次实验。')
            stop.wait(.04)

    def _check_stop(self, stop):
        if stop.is_set() or self.cancel_file.exists():
            raise JointError('联合实验已取消。')
        if time.monotonic() >= self.deadline:
            raise JointError('等待示波器超时或预检已过期，请重新检查设备。')

    def _active(self, state):
        count = _number(state, 'segments')
        # A late snapshot must not authorize motion after the scope could
        # already have consumed all remaining slots.
        age_limit = min(self.interval + 1, (self.capacity - count) * self.interval)
        if (state.get('request_id') != self.request_id or state.get('state') != 'acquiring'
                or state.get('output_dir') != str(self.initial)
                or state.get('interval_s') != self.interval or state.get('max_segments') != self.capacity
                or type(count) is not int or not 0 < count < self.capacity or not _fresh(state, age_limit)):
            raise JointError('未确认本次示波器持续采集，禁止启动导轨。')
        return (count - 1) * self.interval >= 1 - 1e-9

    def before_start(self, stop):
        self._check_stop(stop)
        state = _snapshot(self.box)
        if not self._active(state):
            raise JointError('静止采集不足，未启动导轨。')
        self._check_stop(stop)
        self.accepted = {key: state[key] for key in
                         ('updated_ms', 'interval_s', 'segments', 'max_segments', 'duration_s', 'shot_count')}

    def cancel_wait(self):
        if self.sent_ms is not None:
            (self.box / ('cancel_' + self.request_id)).touch()

    def archive(self, check, control, detail):
        """Run after the PLC task releases the lock. Never delay a stop or heartbeat."""
        deadline = time.monotonic() + self.duration + 45
        while True:
            state = _snapshot(self.box)
            if state.get('request_id') != self.request_id:
                raise JointError('采集会话已变更，未复制日志。')
            if state.get('state') == 'discarded':
                raise JointError('MATLAB 已弃用本次采集，跳过日志归档。')
            if state.get('state') in ('timing', 'downloading', 'complete', 'failed'):
                folder = Path(state['output_dir'])
                if folder.parent != self.initial.parent or not folder.name.startswith('uxr_'):
                    raise JointError('输出目录异常，未复制日志。')
                try:
                    self._verify_session(folder)
                    break
                except (OSError, json.JSONDecodeError):
                    # session.json may be in the middle of a manifest update.
                    pass
            if (state.get('state') == 'empty' or time.monotonic() >= deadline
                    or not _fresh(state, max(45, 3*self.interval+5))):
                raise JointError('未确认 MATLAB 最终输出目录。')
            time.sleep(.2)
        manifest = dict(protocol=PROTOCOL, session_id=self.box.name, request_id=self.request_id,
                        requested_ms=self.sent_ms, scope_before_start=self.accepted,
                        scope_state_at_copy=state['state'], control=control.name,
                        check=check.name if check else None, stop_confirmed=detail.get('stop_confirmed'))
        return archive_logs(folder, check, control, detail.get('backup'), manifest)


def archive_logs(destination, check, control, backup, manifest):
    """Publish a verified directory as a unit, without changing either original."""
    target = destination / 'rail_logs'
    if target.exists():
        raise JointError('目标已有 rail_logs，未覆盖。')
    paths = [folder / name for folder in (check, control) if folder for name in LOG_FILES]
    if backup:
        if not isinstance(backup, str) or Path(backup).name != backup or not backup.startswith('before_') or not backup.endswith('.json'):
            raise JointError('写前备份文件名异常。')
        paths.append(control.parent / backup)
    stage = destination / ('.rail_logs_' + uuid4().hex)
    stage.mkdir()
    digests = {}
    try:
        for source in paths:
            relative = source.relative_to(control.parent)
            if not source.resolve().is_relative_to(control.parent.resolve()):
                raise JointError('日志文件不在本次记录目录中。')
            copy = stage / relative
            copy.parent.mkdir(exist_ok=True)
            shutil.copy2(source, copy)
            digest = _sha256(source)
            if _sha256(copy) != digest:
                raise JointError(f'复制校验失败 · {relative}')
            digests[relative.as_posix()] = digest
        # The directory is published as a unit. Do not recreate a discarded parent.
        (stage / 'experiment.json').write_text(
            json.dumps(dict(manifest, sha256=digests), ensure_ascii=False, allow_nan=False, indent=2),
            encoding='utf8')
        stage.rename(target)
    except Exception:
        shutil.rmtree(stage, ignore_errors=True)
        raise
    return target


def _sha256(path):
    digest = hashlib.sha256()
    with path.open('rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()
