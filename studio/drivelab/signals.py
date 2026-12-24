"""Sampled excitation, causal command shaping and tracking metrics in SI units."""
from math import exp, floor, fsum, isclose, isfinite, pi, sin, sqrt

import numpy as np

from ..hardware.curves import scalar
from ..motion_timing import fixed_steps
from .config import LIMIT
from .identification import identify, identification_message, spectrum, timestep, vector


def _positive(value, label):
    if isinstance(value, bool) or not isfinite(value) or value <= 0:
        raise ValueError(f"{label} 应为有限正数")
    return float(value)


def shaper(kind, frequency_hz, damping_ratio, dt):
    """Return (tick delay, weight) pairs. The frequency is undamped natural frequency."""
    dt = _positive(dt, "采样步长")
    if kind == "none":
        return [(0, 1.)]
    if kind not in ("ZV", "ZVD"):
        raise ValueError("输入整形仅支持 none、ZV、ZVD")
    frequency_hz = _positive(frequency_hz, "整形频率")
    if frequency_hz*dt >= .5:
        raise ValueError(f"整形频率须低于采样率的一半 {0.5/dt:g} Hz")
    if not 0 <= damping_ratio < 1:
        raise ValueError("ZV/ZVD 需要欠阻尼，阻尼比应在 [0, 1) 内")
    omega = 2*pi*frequency_hz
    decay = omega*damping_ratio
    phase = omega*sqrt(1-damping_ratio**2)*dt
    if phase <= pi/LIMIT:
        raise ValueError("整形延迟超过步数上限，请检查频率和步长")
    half = pi/phase
    # At an integer half period the familiar weights are proportional to 1, K.
    # Otherwise split between adjacent ticks. The two rotating phasors add to
    # exactly -1 after undoing damping, avoiding a rounded pulse's phase error.
    nearest = round(half)
    if isclose(nearest, half, rel_tol=1.e-12, abs_tol=1.e-12):
        weights = {0: 1., nearest: exp(-decay*nearest*dt)}
    else:
        k = floor(half)
        weights = {0: 1.,
                   k: exp(-decay*k*dt)*sin((k+1)*phase-pi)/sin(phase),
                   k+1: exp(-decay*(k+1)*dt)*sin(pi-k*phase)/sin(phase)}
    if kind == "ZVD":
        doubled = {}
        for i, a in weights.items():
            for j, b in weights.items():
                doubled[i+j] = doubled.get(i+j, 0.) + a*b
        weights = doubled
    if max(weights) >= LIMIT or min(weights.values()) < 0:
        raise ValueError("整形脉冲超出可用时序，请检查频率和采样步长")
    total = fsum(weights.values())
    return [(i, float(weight/total)) for i, weight in sorted(weights.items())]


def _smooth(ticks, dt, amplitude):
    duration = ticks*dt
    t = np.arange(ticks+1)*dt
    return np.array(scalar(duration, 0, 0, "quintic", amplitude, t)[:3])


def _chirp(ticks, dt, amplitude, low, high):
    if not 0 < low < high < .5/dt:
        raise ValueError(f"扫频须满足 0 < 起点 < 终点 < {0.5/dt:g} Hz")
    duration = ticks*dt
    t = np.arange(ticks+1)*dt
    # Linear instantaneous frequency, with C2 joins to the rest intervals.
    slope = 2*pi*(high-low)/duration
    phase = 2*pi*low*t+.5*slope*t*t
    speed = 2*pi*low+slope*t
    a = pi/duration
    s, c = np.sin(a*t), np.cos(a*t)
    window, dw = s**4, 4*a*s**3*c
    ddw = 4*a*a*(3*s*s*c*c-s**4)
    sine, cosine = np.sin(phase), np.cos(phase)
    values = amplitude*np.array([window*sine, dw*sine+window*speed*cosine,
                                (ddw-window*speed**2)*sine+(2*dw*speed+window*slope)*cosine])
    values[:, (0,-1)] = 0.
    if np.max(np.abs(values[0])) < abs(amplitude)*1.e-8:
        raise ValueError("扫频采样未形成有效行程，请延长运动时间")
    return values


def reference(cfg, dt, start):
    """All times share one physics clock. Prehistory is the start pose, never an implicit zero."""
    dt = _positive(dt, "采样步长")
    duration = _positive(cfg["duration"], "运动时间")
    settle, amplitude, profile = cfg["settle"], cfg["amplitude"], cfg["profile"]
    if not isfinite(start) or not isfinite(amplitude) or not amplitude or not isfinite(settle) or settle < 0:
        raise ValueError("请检查起点、非零激励幅度及非负保持时间")
    ticks = fixed_steps(duration, dt)
    if ticks < 2:
        raise ValueError("运动至少需要两个物理步")
    taps = shaper(cfg.get("shaper","none"), cfg.get("frequency",0), cfg.get("damping_ratio",0), dt)
    delay = taps[-1][0]
    n = 1+ticks+delay+fixed_steps(settle, dt)
    if n > LIMIT:
        raise ValueError("计入整形尾部后超过 100000 步，请缩短运动或保持时间")
    end = ticks
    if profile == "step":
        command = np.zeros((3, ticks+1))
        # The discontinuity has no finite analytic derivatives. Disable its derivative feed-forward.
        command[0, 1:] = amplitude
        end = 1
    elif profile == "smooth":
        command = _smooth(ticks, dt, amplitude)
        command[0, -1] = amplitude
    elif profile == "reverse":
        first = ticks//2
        outward = _smooth(first, dt, amplitude)
        back = _smooth(ticks-first, dt, -amplitude)
        back[0] += amplitude
        command = np.concatenate((outward, back[:, 1:]), axis=1)
        command[0, first], command[0, -1] = amplitude, 0.
    elif profile == "chirp":
        command = _chirp(ticks, dt, amplitude, cfg["start_hz"], cfg["end_hz"])
    else:
        raise ValueError("未知激励方式")
    extended = np.pad(command, ((0,0), (0,n-ticks-1)), mode="edge")
    shaped = np.zeros_like(extended)
    for lag, weight in taps:
        shaped[:, lag:] += weight*extended[:, :n-lag]
    shaped[:, end+delay:] = command[:, -1:]
    return dict(t=(np.arange(n)*dt).tolist(), raw=(start+extended[0]).tolist(),
                target=(start+shaped[0]).tolist(), velocity=shaped[1].tolist(),
                acceleration=shaped[2].tolist(), motion_end=float((end+delay)*dt))


def _rms(x):
    return float(np.sqrt(np.mean(x*x)))


def analyze(ref, trace):
    """Track the shaped command and analyze the actual post-motion position, not encoder noise."""
    t, raw, target, position = map(vector, (ref["t"], ref["raw"], ref["target"], trace["position"]))
    dt = timestep(t)
    end = ref["motion_end"]
    if any(a.size != t.size for a in (raw, target, position)) or not t[0] <= end <= t[-1]:
        raise ValueError("参考与反馈必须时序一致，运动结束时间须位于记录中")
    first = int(np.searchsorted(t, end))
    error = position-target
    tail = error[first:]
    final = float(target[-1])
    excursion = float(np.max(np.abs(raw-raw[0])))
    band = max(excursion*.02, 1e-12)
    outside = np.flatnonzero(np.abs(position[first:]-final) > band)
    stable = first+(int(outside[-1])+1 if len(outside) else 0)
    # Do not declare settling from a single in-band terminal sample.
    settling = float(t[stable]-end) if stable < t.size and t[-1]-t[stable] >= .05-1e-12 else -1.
    signed = float(np.sign(final-raw[0]))
    overshoot = np.max((position-final)*signed) if signed else 0.
    metrics = dict(rmse=_rms(error), peak_error=float(np.max(np.abs(error))),
                   final_error=abs(float(error[-1])), residual_rms=_rms(tail),
                   vibration_rms=float(np.std(tail)), bias=float(np.mean(tail[-max(1,len(tail)//10):])),
                   settling_s=settling, overshoot=max(0.,float(overshoot)),
                   raw_rmse=_rms(position-raw))
    return dict(metrics=metrics, spectrum=spectrum(tail, dt), identification=identify(t[first:], tail))
