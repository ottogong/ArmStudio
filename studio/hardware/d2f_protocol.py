"""XH09 D2F2–D2F7 wire format. Angles are converted once, at the UART boundary."""
import re

from .d2f_raw import decode_batch

DEG = 360 / 16384
SPAN_FIRMWARES = ("D2F6", "D2F7")
ELBOW_FIRMWARES = ("D2F4", "D2F5", *SPAN_FIRMWARES)
FIRMWARES = ("D2F2", "D2F3", *ELBOW_FIRMWARES)
# E90 is the span between stops, with signed net steps about the centre.
ELBOW_GOALS = {"E5": 160, "E15": 467, "E45": 1400, "E90": 2800}
GOALS = {"PROBE": 64, "RAMP": 155, "QUINT": 155, "S15": 467, "S45": 1400, "S90": 2800,
         **ELBOW_GOALS}
_STAGES = ("SETTLE", "OUT", "WAIT_OUT", "BACK", "WAIT_BACK", "DONE")
_SPAN_STAGES = (*_STAGES[:-1], "CENTER", "WAIT_CENTER", "DONE")
_OPTIONAL = {"peak", "final", "released", "unheld"}
_ANGLES = {"j1", "j2", "delta", "drift", "target"} | _OPTIONAL
_PASSIVE_FIELDS = (_ANGLES - {"target"}) | {"seq", "errors", "age_ms", "retries"}
_BIT, _UINT, _RAW, _DELTA = (0, 1), (0, 0xffffffff), (0, 16383), (-8192, 8192)
# Protocol.h::report() order. D2F2 ends at remaining_ms. The two trim slots
# are reserved and MUST be zero (these experiments never correct position).
_BOUNDS = {
    "enabled": _BIT, "ready": _BIT, "sign": (-1, 1), "seq": _UINT, "errors": _UINT,
    "j1": _RAW, "j2": _RAW, "delta": _DELTA, "drift": _DELTA, "target": _DELTA, "steps": (-1400, 2800),
    "trim_out": (0, 0), "trim_back": (0, 0), "peak": _DELTA, "final": _DELTA, "age_ms": _UINT,
    "pins_ok": _BIT, "released": _DELTA, "unheld": _DELTA, "group": _BIT, "remaining_ms": (0, 120000),
    "retries": _UINT,
}


def stages(mode):
    return _SPAN_STAGES if mode == "E90" else _STAGES


def valid_steps(mode, phase, steps):
    if type(steps) is not int:
        return False
    if mode != "E90":
        return 0 <= steps <= GOALS.get(mode, 0)
    if phase in ("SETTLE", "WAIT_CENTER", "DONE"):
        return steps == 0
    if phase == "OUT":
        return 0 <= steps <= 1400
    if phase == "WAIT_OUT":
        return steps == 1400
    if phase == "WAIT_BACK":
        return steps == -1400
    if phase == "CENTER":
        return -1400 <= steps <= 0
    return phase in ("BACK", "FAULT") and -1400 <= steps <= 1400


def decode(line):
    size = 6 + len(_BOUNDS)
    parts = line.split(" ", size)
    if len(parts) < 2 or parts[0] != "XH09" or parts[1] not in FIRMWARES:
        raise ValueError("请选择装有 XH09 D2F2 至 D2F7 测量固件的串口。")
    passive = parts[1] == "D2F7"
    batch = parts.pop() if passive and len(parts) > size else ""
    if len(parts) != size - (parts[1] == "D2F2"):
        raise ValueError("双路角度回执字段数量与固件不符。")
    _, firmware, phase, reason, mode, ticket, *values = parts
    if mode in ELBOW_GOALS and firmware not in ELBOW_FIRMWARES:
        raise ValueError("J2 往返仅支持 D2F4 至 D2F7 固件。")
    if mode == "E90" and firmware not in SPAN_FIRMWARES:
        raise ValueError("J2 90° 跨度往返需要 D2F6 或 D2F7 固件。")
    if (phase not in (*stages(mode), "HELD", "IDLE", "FAULT")
            or not re.fullmatch("[A-Z][A-Z0-9_]{0,31}", reason)
            or mode not in ("LOCK", "NONE", *GOALS)
            or not re.fullmatch("[0-9a-f]{8}", ticket)):
        raise ValueError("双路角度回执标识无效。")
    s = {"firmware": firmware, "phase": phase, "reason": reason, "mode": mode, "ticket": ticket, "retries": None}
    if passive:
        # Capture is optional. Never reinterpret a damaged batch as a board
        # fault or lose the independently checked ticket and step counters.
        try:
            s.update(samples=decode_batch(batch), sample_gap=False)
        except ValueError:
            s.update(samples=[], sample_gap=True)
    for (key, (lo, hi)), value in zip(_BOUNDS.items(), values):
        n = int(value) if re.fullmatch("-?[0-9]{1,10}", value) else None
        if passive and key in _PASSIVE_FIELDS:
            if key in ("j1", "j2"):
                s[key + "_error"] = min(n, 0) if n is not None and -4 <= n <= hi else None
                if n in (-1, -2, -3, -4):
                    s[key] = None
                    continue
            if key in _ANGLES and n == 32767:
                s[key] = None
                continue
            if n is None or not lo <= n <= hi:
                s[key] = None
                s["sample_gap"] = True
                continue
        if n is None:
            raise ValueError(f"回执 {key} 格式无效。")
        if key in _OPTIONAL and n == 32767:
            s[key] = None
        elif not lo <= n <= hi:
            raise ValueError(f"回执 {key} 越界。")
        else:
            s[key] = n * DEG if key in _ANGLES else n

    running = phase in stages(mode)[:-1]
    if (not valid_steps(mode, phase, s["steps"])
            or s["enabled"] != int(running or s["group"])
            or s["enabled"] and ticket == "00000000"
            or not s["group"] and s["remaining_ms"]
            or s["group"] and (phase in ("FAULT", "IDLE") or not passive and s["released"] is not None)):
        raise ValueError("双轴保持、脉冲或使能状态不一致。")
    if (running and (reason != "RUN" or s["ready"] or mode == "NONE"
                     or mode == "LOCK" and (phase != "SETTLE" or not s["group"]))
            or phase == "HELD" and (mode != "LOCK" or not s["group"])
            or phase == "IDLE" and mode != "NONE"
            or phase == "DONE" and mode not in GOALS
            or not running and phase != "FAULT" and phase != reason):
        raise ValueError("板端动作阶段与回执不符。")
    # HardwareService expects a per-axis bitmask. Only one bit is sent on
    # this firmware because it always enables or releases BOTH drivers.
    s.update(holding=bool(s["group"]), enabled=3 if s["enabled"] else 0)
    return s


def check_motion(s, previous, elbow_sign=0):
    """Check J5-increasing shoulder moves and the signed elbow reference from E5."""
    mode, phase, n = s["mode"], s["phase"], s["steps"]
    sequence = stages(mode)
    if phase not in sequence or previous is None and phase != "SETTLE":
        raise RuntimeError("启动或运动阶段异常。")
    goal = GOALS[mode]
    counts = (goal * 16384 + 5600) // 11200
    span = mode == "E90"
    decreasing = phase in ("BACK", "WAIT_BACK")
    latched = phase in ("CENTER", "WAIT_CENTER", "DONE") if span else decreasing or phase == "DONE"
    if previous:
        # Both pauses exceed the 240 ms watchdog. The S90 reverse leg starts
        # at 2800 net steps, including its second motor settling interval.
        advance = sequence.index(phase) - sequence.index(previous["phase"])
        if (advance not in (0, 1)
                or (n - previous["steps"]) * (-1 if decreasing else 1) < 0):
            raise RuntimeError("往返阶段或脉冲进度异常。")
    sign = s["sign"]
    passive = s["firmware"] == "D2F7"
    if passive:
        if sign != 1:
            raise RuntimeError("D2F7 预设方向标识异常。")
    elif mode in ELBOW_GOALS:
        # E5 may learn polarity during the outward leg or at the turnaround.
        # Never accept a reversal or let a later E5 overwrite a learned sign.
        prior_sign = previous["sign"] if previous else 0
        if (mode != "E5" and not elbow_sign
                or not sign and (latched or mode != "E5" or prior_sign)
                or sign and (elbow_sign not in (0, sign) or prior_sign not in (0, sign))):
            raise RuntimeError("J2 传感器方向缺失或与首次 5° 往返不符。")
    elif sign != int(latched):
        raise RuntimeError("J1 传感器方向异常。")
    target = counts
    if span:
        target = -2048 if decreasing else 2048
    if (not valid_steps(mode, phase, n)
            or not span and phase in ("SETTLE", "WAIT_BACK", "DONE") and n
            or not span and phase == "WAIT_OUT" and n != goal
            or s["target"] != (0 if latched else target * DEG)
            or not passive and (s["final"] is not None) != (phase == "DONE")):
        raise RuntimeError("指令角或回位计数异常。")
    if passive:
        return
    if latched:
        if (s["peak"] is None or abs(s["peak"] - counts * DEG) > (84 if span else 42) * DEG
                or s["unheld"] is None
                or previous["peak"] is not None and (previous["peak"] != s["peak"]
                                                     or previous["unheld"] != s["unheld"])):
            raise RuntimeError("去程停稳读数缺失或异常。")
    elif s["peak"] is not None or span and s["unheld"] is not None:
        raise RuntimeError("意外的去程停稳读数。")
