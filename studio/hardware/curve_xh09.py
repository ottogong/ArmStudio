"""D2V15 的独立只读预览。固件计时表不采用用户修改的规划参数。"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from math import cos, radians, sin

import numpy as np

from .curves import Trace, scalar, smooth5
from .profile_xh09 import JOINTS as NAMES, RATIO
from .xh09_geometry import STEPS_PER_TURN, plan_circle, plan_line
from .xh09_presets import CIRCLE_EDGES, ELBOW_QUINTIC, LEG_QUINTIC, QUINTIC_PERIODS, SWEEP_STEPS


STEP = 360 / STEPS_PER_TURN
ORIGIN = np.array([0., 90.])
SETTLE, END, REVERSE = .4, .6, .655
TICK_US = 250


@dataclass(frozen=True)
class Preset:
    mode: str
    curve: str
    size: int  # 直线/圆为 mm，单轴为每程脉冲数
    axis: int = 0
    period_ms: float = 0.


def _catalog():
    for mm in (10, 35):
        yield Preset("line", "quintic", mm)
    for radius in CIRCLE_EDGES:
        yield Preset("circle", "quintic", radius)
        if radius != 100:
            yield Preset("circle", "flat", radius)
    for ms in LEG_QUINTIC:
        yield Preset("leg", "quintic", 2800, 1, ms)
    yield Preset("leg", "trapezoid", 2800, 1, 4)
    for count, periods in ELBOW_QUINTIC.items():
        for kind in ("trapezoid", "quintic"):
            for ms in periods:
                yield Preset("elbow", kind, count, 2, ms)
    for count in SWEEP_STEPS.values():
        yield Preset("sweep", "trapezoid", count, 1, 4)
    for axis in (1, 2):
        for count in (32, 64, 96, 155):
            for kind in ("trapezoid", "flat"):
                for ms in ((12,) if axis == 1 else (12, 8)):
                    yield Preset("jog", kind, count, axis, ms)
    for ms in (10, 8, 6, 4):
        yield Preset("jog", "trapezoid", 155, 1, ms)
    for ms in QUINTIC_PERIODS:
        yield Preset("jog", "quintic", 155, 1, ms)


PRESETS = tuple(_catalog())


@lru_cache(maxsize=32)
def _quintic_edges(count, ticks):
    """按原 quintic_table 的整型半刻度比较求根，恰逢中点向后取整。"""
    d = 2 * ticks
    points = []
    for k in range((count+1)//2):
        lo, hi = 0, ticks
        target = (2*k+1)*d**5
        while lo < hi:
            mid = (lo+hi)//2
            n = 2*mid+1
            position = n**3 * (10*d*d - 15*n*d + 6*n*n)
            if 2*count*position <= target:
                lo = mid+1
            else:
                hi = mid
        points.append(lo)
    return np.array(points + [ticks-x for x in reversed(points[:count//2])]) * TICK_US


def _ramp_time(x, duration):
    """复现 Motion::rampTime 的严格小于判定，刚好半格时向前取整。"""
    lower = np.floor(np.sqrt(x*duration)/TICK_US).astype(np.int64)
    return (lower + ((lower*TICK_US+125)**2 < x*duration)) * TICK_US


def _timing(preset):
    n, period = preset.size, int(preset.period_ms*1000)
    if preset.curve == "quintic":
        total = n * period * 15 // 8
        return total, total/2, total/2, _quintic_edges(n, total//TICK_US)
    if preset.curve == "flat":
        # 恒速直启在段首即发首脉冲；末脉冲保持高电平 500 µs 后开始停顿。
        return (n-1)*period+500, 0, 0, np.arange(n)*period
    accel = 200000 if preset.mode == "jog" or n == 160 else 1000000
    decel = 500000 if preset.mode == "jog" and period == 4000 else accel
    total = n*period + (accel+decel)//2
    first = (2*np.arange(n, dtype=np.int64)+1)*period
    last = first[::-1]
    edges = np.where(first < accel, _ramp_time(first, accel),
                     np.where(last < decel, total-_ramp_time(last, decel),
                              ((first+accel+250)//500)*TICK_US))
    return total, accel, decel, edges


def _xy(angles):
    a, b = np.radians(angles).T
    return np.column_stack((300*np.cos(a)+250*np.cos(a+b), 300*np.sin(a)+250*np.sin(a+b)-150))


def _inverse(x, y):
    # 输入 S4 世界 XY，切换到底座坐标。固件只用正肘分支。
    y = y + 150
    b = np.arccos((x*x+y*y-300**2-250**2)/(2*300*250))
    a = np.arctan2(y, x) - np.arctan2(250*np.sin(b), 300+250*np.cos(b))
    return np.degrees(np.column_stack((a, b)))


def _one_axis(p, direction):
    duration, accel, decel, edge = _timing(p)
    duration, accel, decel, edge = duration/1e6, accel/1e6, decel/1e6, edge/1e6
    sign = 1 if (direction == "A") == (p.axis == 1) else -1
    start = 90. if p.axis == 2 or (p.mode == "leg" and direction == "B") else 0.
    delta = sign*p.size*STEP
    t = np.unique(np.r_[np.linspace(0., duration, 501), accel, duration-decel])
    data = np.column_stack(scalar(duration, accel, decel, p.curve, delta, t))
    times = [0., SETTLE]
    samples = [[start, 0., 0., 0.]] * 2
    pulse_t = [0.]
    pulse_q = [start]
    edges = []
    begin = SETTLE
    for turn in range(1 if p.mode == "leg" else 2):
        polarity, base = (-1, start+delta) if turn else (1, start)
        segment = polarity * data
        segment[:, 0] += base
        times.extend(begin+t)
        samples.extend(segment)
        pulse_t.extend(begin+edge)
        edges.extend(begin+edge)
        pulse_q.extend(base + polarity*sign*STEP*np.arange(1, p.size+1))
        end = begin+duration
        times.append(end)
        samples.append([base+polarity*delta, 0., 0., 0.])
        begin = end+REVERSE
    times.append(end+END)
    samples.append(samples[-1])
    pulse_t.append(times[-1])
    pulse_q.append(pulse_q[-1])
    q, v, a, j = (arr[:, None] for arr in np.asarray(samples).T)
    stepped = np.asarray(pulse_q)[:, None]

    def tip(values):
        pair = np.tile(ORIGIN, (len(values), 1))
        pair[:, p.axis-1] = values[:, 0]
        return _xy(pair)

    return Trace((NAMES[p.axis-1],), np.asarray(times), q, v, a, j, np.asarray(pulse_t), stepped,
                 (np.asarray(edges),), duration, STEP*1000/p.period_ms, abs(delta)/duration,
                 p.curve, tip(q), tip(stepped), accel, decel,
                 motor_rpm=STEP*1000/p.period_ms*RATIO/6)


def _synchronized(p, angle):
    size = p.size
    if p.mode == "line":
        plan = plan_line(size, angle)
        dt = plan["frame_us"]/1e6
        length = plan["leg_frames"]
        distance = smooth5(np.arange(length+1)/length)*size
        points = np.column_stack((300+cos(radians(angle))*distance, 100+sin(radians(angle))*distance))
        dwell = plan["frames"]-2*length
        xy = np.vstack((points, np.tile(points[-1], (dwell, 1)), points[-2::-1]))
        counts = np.asarray(plan["positions"])
        q = _inverse(*xy.T)
    else:
        quintic = p.curve == "quintic"
        plan = plan_circle(size, quintic)
        length = plan["frames"]
        dt = plan["frame_us"]/1e6
        u = np.arange(length+1)/length
        phase = 2*np.pi*(smooth5(u) if quintic else u)
        x = 300+size*(np.cos(phase)+np.sin(phase)-1)/np.sqrt(2)
        y = 100+size*(np.sin(phase)-np.cos(phase)+1)/np.sqrt(2)
        xy, q = np.column_stack((x, y)), _inverse(x, y)
        counts = np.asarray(plan["positions"])
    stepped = ORIGIN + counts*STEP
    t = SETTLE+np.arange(len(q))*dt
    edges = tuple(t[1:][d != 0] for d in np.diff(counts, axis=0).T)

    def pad(a):
        return np.vstack((a[0], a, a[-1]))

    # 联动角导数用共同帧间隔对连续逆解差分，避免对微步阶梯求导。
    derivatives = []
    current = q
    for _ in range(3):
        current = np.gradient(current, dt, axis=0, edge_order=2)
        derivatives.append(np.vstack(([0., 0.], current, [0., 0.])))
    schedule = np.r_[0., t, t[-1]+END]
    return Trace(NAMES, schedule, pad(q), *derivatives, schedule, pad(stepped), edges, length*dt,
                 curve=p.curve, xy=pad(xy), pulse_xy=pad(_xy(stepped)))


def preview_preset(preset, *, angle=90, direction="A"):
    if (not isinstance(preset, Preset) or type(preset.size) is not int or type(preset.axis) is not int
            or type(preset.period_ms) not in (int, float) or preset not in PRESETS):
        raise ValueError("不支持此固件组合")
    if (type(angle) is not int or not 0 <= angle <= 359 or direction not in ("A", "B")
            or (direction == "B" and preset.mode not in ("jog", "leg"))):
        raise ValueError("方向不属于此预设")
    return _one_axis(preset, direction) if preset.axis else _synchronized(preset, angle)
