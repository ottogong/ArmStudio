"""同一个现场的固定步长推进。窗口只提供唤醒，渲染和设备不驱动物理时钟。"""
from collections import deque
from math import isfinite
from numbers import Integral
from sys import float_info
from time import perf_counter

from .motion_timing import fixed_steps


def advance_fixed(session, steps, *, cancelled=None):
    """显式批处理和单步允许在暂停时运行。取消时返回实际完成量。"""
    if isinstance(steps, bool) or not isinstance(steps, Integral) or steps < 0:
        raise ValueError("steps 须为非负整数物理步数")
    stop = cancelled if callable(cancelled) else getattr(cancelled, "is_set", None)
    if cancelled is not None and not callable(stop):
        raise TypeError("cancelled 须为 Event 或无参数的取消函数")
    for i in range(steps):
        if stop is not None and stop():
            return i
        session.step()
    return int(steps)


def duration_ticks(seconds, dt):
    seconds = float(seconds)
    if not isfinite(seconds) or seconds < 0:
        raise ValueError("等待时间必须为有限非负秒数")
    return fixed_steps(seconds, dt)


class SimulationScheduler:
    """单一推进者。Session 持有物理状态，ScriptRunner 持有 RPC、断点及指令时钟。"""
    MAX_ELAPSED = .08
    MAX_STEPS = 200

    def __init__(self, session=None, runner=None, *, clock=perf_counter):
        self.now = clock
        self.speed = 1.
        self._ticking = False
        self.bind(session, runner)

    def bind(self, session, runner=None):
        if runner is not None and runner.session is not session:
            raise ValueError("脚本与仿真调度须绑定相同现场")
        self.session, self.runner = session, runner
        self.events = deque(maxlen=128)
        self.dropped_wall_s = 0.
        self.dropped_steps = self.catchups = 0
        self.epoch()

    def epoch(self, *, paused=False):
        """启动、暂停、单步、恢复断点及换现场后禁止补走等待期间的时间。"""
        self.transport_paused = paused
        self._last = self.now()
        self._credit = 0.
        self._rate_origin = self.actual_speed = None

    @property
    def command_clock(self):
        return bool(self.runner and self.runner.active and self.runner.command_clock)

    @property
    def breakpoint(self):
        return self.runner is not None and self.runner.debug_pause is not None

    def set_speed(self, speed):
        if (type(speed) not in (int, float) or not 0 < speed <= float_info.max
                or not isfinite(float(speed)*self.MAX_ELAPSED/self.session.dt)):
            raise ValueError("仿真倍率应为可换算到物理步数的有限正数")
        if speed != self.speed:
            if self.session.status == "running" and not self.command_clock:
                self.tick()  # 先按旧倍率结算，保留不足一步的余量。
            self.speed = float(speed)
            self._rate_origin = self.actual_speed = None

    def transport(self, action):
        if action not in ("start", "pause", "step", "reset", "stop"):
            raise ValueError("未知仿真操作")
        if self.breakpoint and action in ("start", "step", "pause"):
            return False
        if self.runner and action in ("reset", "stop"):
            self.runner.stop()
        if action == "step":
            self.session.pause()
        getattr(self.session, action)()
        self.epoch(paused=action in ("pause", "step"))
        return True

    def run_steps(self, steps, *, cancelled=None):
        """同步快进，不能在运行脚本时抢占其时钟。"""
        if self._ticking or (self.runner and self.runner.active):
            raise RuntimeError("仿真时钟正由其他操作驱动")
        try:
            self._ticking = True
            return advance_fixed(self.session, steps, cancelled=cancelled)
        finally:
            self._ticking = False
            self.epoch(paused=self.transport_paused)

    def run_for(self, seconds, *, cancelled=None):
        return self.run_steps(duration_ticks(seconds, self.session.dt), cancelled=cancelled)

    def _measure(self, now):
        sim = self.session.clock
        if self.session.status != "running" or self.command_clock:
            self._rate_origin = self.actual_speed = None
        elif self._rate_origin is None or sim < self._rate_origin[1]:
            self._rate_origin = (now, sim)
            self.actual_speed = None
        else:
            wall, then = self._rate_origin
            if now-wall >= .5:
                self.actual_speed = (sim-then)/(now-wall)
                self._rate_origin = (now, sim)

    def tick(self):
        """一次单调时间结算。模态对话框再次唤醒时不允许重入或重复 poll。"""
        if self._ticking:
            return
        self._ticking = True
        session, runner = self.session, self.runner
        try:
            now = self.now()
            raw = max(0., now-self._last)
            self._last = now
            if runner and not self.transport_paused:
                runner.poll()
            if session is not self.session:
                return
            if session.status == "running" and not self.breakpoint:
                speed = 1. if self.command_clock else self.speed
                elapsed = min(self.MAX_ELAPSED, raw)
                self._credit += elapsed*speed
                due = int(self._credit/session.dt + 1e-10)
                count = min(self.MAX_STEPS, due)
                if due > 1 or raw > elapsed:
                    self.catchups += int(due > 1)
                    self.dropped_wall_s += raw-elapsed
                    self.dropped_steps += due-count
                    self.events.append(dict(host_s=now, simulation_s=session.clock, elapsed_s=raw,
                                            discarded_s=raw-elapsed, due=due, budget=count,
                                            speed=speed, command_clock=self.command_clock))
                if count:
                    if runner is not None:
                        runner.advance_clock(count)
                    else:
                        session.advance(count)
                    self._credit = max(0., self._credit-due*session.dt)
            else:
                self._credit = 0.
            self._measure(now)
        except Exception:
            if runner:
                runner.stop()
            session.pause()
            self.epoch()
            raise
        finally:
            self._ticking = False
