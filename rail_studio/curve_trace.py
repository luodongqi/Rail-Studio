"""Compare sampled drive commands with the host stop request, off the control thread."""


class CurveTrace:
    def __init__(self, task):
        self.straight = task.sign * task.hz
        self.curve = task.sign * task.curve_hz
        self.before = self.after = None
        self.stop_idle_setpoint = False
        self.entry = None
        self.cycles = 0
        self.first_cycle = None

    def observe(self, row):
        if row['phase'] == '停车确认' and self.after is None:
            self.after = (row['d506_time_s'], row['D506'])
            # Original automatic network 1 loads signed D502 in step 0.
            # This can happen even if neither entry sensor was activated.
            self.stop_idle_setpoint = (row['D202'] == 0 and not row['M21']
                                       and row['D506'] == (-1 if row['M500'] else 1) * row['D502'])
        if row['phase'] != '运动' or not row['M21'] or row['D202'] != 10:
            return
        for stamp, hz in ((row['d506_time_s'], row['D506']),
                          (row['d506_late_time_s'], row['D506_late'])):
            previous = self.before[1] if self.before else None
            if hz == self.curve and previous == self.straight:
                self.entry = stamp
            elif hz != self.curve:
                if hz == self.straight and self.entry is not None:
                    self.cycles += 1
                    if self.first_cycle is None:
                        self.first_cycle = dict(entry_s=self.entry, exit_s=stamp)
                self.entry = None
            self.before = (stamp, hz)

    def result(self, stop_s):
        if self.before is None or stop_s is None:
            return None
        end_s, hz = self.before
        if end_s > stop_s or (self.after and self.after[0] < stop_s):
            return None
        if self.entry is not None:
            ms = (stop_s - self.entry) * 1000
            lead = f' {ms:.1f} ms' if ms >= 0.05 else ''
            note = f'M12 前{lead} 已读到直线切回弯道指令'
        elif hz == self.straight and self.stop_idle_setpoint:
            gap = (stop_s-end_s)*1000
            lead = f' {gap:.2f} ms' if gap >= 0.005 else ''
            note = f'M12 前{lead} 仍为直线指令。退出自动运行后的空闲设定不计作入弯'
        elif hz == self.straight and self.after and self.after[1] == self.curve:
            note = '末次运动读数为直线，停车确认时为弯道，切换与 M12 先后未定'
        elif hz == self.straight:
            note = 'M12 前最后一次回读为直线指令'
        elif hz == self.curve:
            note = 'M12 前末次为弯道指令，未确认从直线切回'
        else:
            note = 'M12 前最后一次 D506 与两档设定不符'
        if self.cycles:
            note = f'M12 前采到 {self.cycles} 次直线→弯道→直线指令 · ' + note
        return dict(summary=note, cycles=self.cycles, m12_s=stop_s,
                    first_cycle=self.first_cycle, stop_idle_setpoint=self.stop_idle_setpoint,
                    last_motion_s=end_s, last_motion_hz=hz, final_entry_s=self.entry,
                    first_stop_s=self.after[0] if self.after else None,
                    first_stop_hz=self.after[1] if self.after else None)
