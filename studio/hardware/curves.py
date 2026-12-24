"""纯数值离线预演。理论角、离散指令角与观察值分别保留各自时钟。"""
from __future__ import annotations

from dataclasses import dataclass
from math import floor, isfinite

import numpy as np

from .profiles import pulses_per_turn, validate_profile


@dataclass
class Series:
    """普通曲线的横轴为秒。XY 图的两个轴均为 mm。"""
    x: np.ndarray
    y: np.ndarray
    step: bool = False


@dataclass
class Trace:
    # 各列与 names 一一对应，各行与 time_s 一一对应。
    names: tuple[str, ...]
    time_s: np.ndarray
    angle: np.ndarray
    speed: np.ndarray
    acceleration: np.ndarray
    jerk: np.ndarray
    pulse_s: np.ndarray
    pulse_angle: np.ndarray
    edges_s: tuple[np.ndarray, ...]
    leg_s: float
    peak_deg_s: float | None = None
    average_deg_s: float | None = None
    curve: str = ""
    xy: np.ndarray | None = None
    pulse_xy: np.ndarray | None = None
    accel_s: float | None = None
    decel_s: float | None = None
    search_s: float | None = None
    motor_rpm: float | None = None

    @property
    def total_s(self):
        return float(self.time_s[-1])

    def series(self, metric):
        if metric == "xy":
            if self.xy is None:
                return {}
            return {"theory": Series(*self.xy.T), "pulse": Series(*self.pulse_xy.T)}
        result = {}
        for i, name in enumerate(self.names):
            if metric == "interval":
                times = self.edges_s[i]
                if len(times) > 1:
                    result[name] = Series(times[1:], np.diff(times) * 1000)
            elif metric in ("angle", "speed", "acceleration", "jerk"):
                result[name] = Series(self.time_s, getattr(self, metric)[:, i])
            elif metric == "pulse":
                result[name] = Series(self.pulse_s, self.pulse_angle[:, i], True)
            else:
                raise ValueError("未识别的预览量")
        return result


def smooth5(u):
    return u**3 * (10 + u * (-15 + 6*u))


def scalar(duration, accel, decel, curve, delta, t):
    """解析角度、角速度、角加速度与加加速度。梯形切换点的冲激不画成有限峰值。"""
    u = t / duration
    if curve == "quintic":
        return (delta * smooth5(u), delta/duration * 30*u**2*(1-u)**2,
                delta/duration**2 * 60*u*(1-u)*(1-2*u),
                delta/duration**3 * 60*(1-6*u+6*u**2))
    if curve == "flat":
        return delta*u, np.full_like(t, delta/duration), np.zeros_like(t), np.zeros_like(t)
    if curve != "trapezoid":
        raise ValueError("未知曲线")
    v = delta / (duration - .5*(accel + decel))
    start, end, remain = t < accel, t > duration-decel, duration-t
    position = np.where(start, .5*v*t*t/accel,
                        np.where(end, delta - .5*v*remain*remain/decel, v*(t-accel/2)))
    speed = np.where(start, v*t/accel, np.where(end, v*remain/decel, v))
    acceleration = np.where(start, v/accel, np.where(end, -v/decel, 0.))
    return position, speed, acceleration, np.zeros_like(t)


def crossing_times(count, duration, accel, decel, curve):
    """连续轨迹越过 0.5、1.5… 脉冲处的时刻。适配器另行处理计时器的取整。"""
    fractions = (np.arange(count) + .5) / count
    if curve == "quintic":
        low, high = np.zeros(count), np.ones(count)
        for _ in range(46):
            mid = (low+high)*.5
            left = smooth5(mid) < fractions
            low, high = np.where(left, mid, low), np.where(left, high, mid)
        return (low+high) * (.5*duration)
    travel = duration - (accel+decel)/2
    first, last = fractions*travel, (1-fractions)*travel
    return np.where(first < accel/2, np.sqrt(2*first*accel),
                    np.where(last < decel/2, duration-np.sqrt(2*last*decel), first+accel/2))


def preview_axis(profile, name, delta_deg):
    """单轴相对角，整脉冲四舍五入后再计算时长。无固件假设和串口依赖。"""
    validate_profile(profile)
    if name not in profile["joints"] or type(delta_deg) not in (int, float) or not 0 < abs(delta_deg) <= 36000:
        raise ValueError("请选择有效关节并输入非零行程，最大 36000°")
    entry = profile["joints"][name]
    step = 360 / pulses_per_turn(entry["hardware"])
    count = floor(abs(delta_deg)/step + .5)
    if not 1 <= count <= 50000:
        raise ValueError("离线交互预览限 1～50000 个脉冲，请调整行程或传动参数")
    delta = count * (step if delta_deg > 0 else -step)
    plan = entry["planning"]
    mode = "short" if abs(delta_deg) < plan["threshold_deg"] else "long"
    curve, cruise = plan[mode+"_curve"], count*plan[mode+"_ms"]/1000
    if curve == "quintic":
        duration = cruise*1.875
        accel = decel = duration/2
        peak = abs(delta)/cruise
    else:
        accel, decel = plan["accel_ms"]/1000, plan["decel_ms"]/1000
        # 行程过短，保持斜率，自动降峰速为三角形。
        ratio = min(1., (2*cruise/(accel+decel))**.5)
        accel, decel = accel*ratio, decel*ratio
        duration = cruise/ratio + .5*(accel+decel)
        peak = abs(delta)*ratio/cruise
    edges = crossing_times(count, duration, accel, decel, curve)
    t = np.unique(np.r_[np.linspace(0, duration, 501), accel, duration-decel])
    values = scalar(duration, accel, decel, curve, delta, t)
    stepped = np.r_[0, np.arange(1, count+1)*delta/count, delta]
    return Trace((name,), t, *(array[:, None] for array in values),
                 np.r_[0., edges, duration], stepped[:, None], (edges,), duration,
                 peak, abs(delta)/duration, curve, accel_s=accel, decel_s=decel,
                 search_s=abs(delta_deg)/plan["search_deg_s"], motor_rpm=peak*entry["hardware"]["ratio"]/6)


def observation_series(records, device_id, name, unit="deg"):
    """最近一个连接中的连续观测。保留来源，不拼接跨连接、跨缺测和时间倒退的数据。"""
    rows, connection, mock, motion = [], None, None, None
    gap = False
    for row in records:
        if row.get("event") != "sample" or row.get("device_id") != device_id:
            continue
        key = row.get("connection_id")
        current = row.get("motion_id")
        if connection != key or mock != row.get("is_mock") or (current and current != motion):
            rows.clear()
            connection, mock, motion = key, row.get("is_mock"), current
        t = row.get("host_s")
        value = row.get("measured_"+unit, {}).get(name)
        if not key or type(mock) is not bool or any(type(v) not in (int, float) or not isfinite(v)
                                                   for v in (value, t)):
            gap = True
            continue
        # 同时戳的有序观察仍可画点，不对它们计算导数。
        if gap or (rows and t < rows[-1][0]):
            rows.clear()
        gap = False
        rows.append((t, value))
    if not rows:
        return {}
    ts, pos = np.asarray(rows).T
    return {"mock" if mock else "measured": Series(ts - ts[0], pos)}
