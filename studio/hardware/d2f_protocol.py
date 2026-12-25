"""XH09 D2F2–D2F4 wire format. Angles are converted once, at the UART boundary."""
import re

DEG = 360 / 16384
ELBOW_GOALS = {"E5": 160, "E15": 467, "E45": 1400}
GOALS = {"PROBE": 64, "RAMP": 155, "QUINT": 155, "S15": 467, "S45": 1400, "S90": 2800,
         **ELBOW_GOALS}
_STAGES = ("SETTLE", "OUT", "WAIT_OUT", "BACK", "WAIT_BACK", "DONE")
_OPTIONAL = {"peak", "final", "released", "unheld"}
_ANGLES = {"j1", "j2", "delta", "drift", "target"} | _OPTIONAL
_BIT, _UINT, _RAW, _DELTA = (0, 1), (0, 0xffffffff), (0, 16383), (-8192, 8192)
# Protocol.h::report() order. D2F2 ends at remaining_ms. The two trim slots
# are reserved and MUST be zero (these experiments never correct position).
_BOUNDS = {
    "enabled": _BIT, "ready": _BIT, "sign": (-1, 1), "seq": _UINT, "errors": _UINT,
    "j1": _RAW, "j2": _RAW, "delta": _DELTA, "drift": _DELTA, "target": _DELTA, "steps": (0, 2800),
    "trim_out": (0, 0), "trim_back": (0, 0), "peak": _DELTA, "final": _DELTA, "age_ms": _UINT,
    "pins_ok": _BIT, "released": _DELTA, "unheld": _DELTA, "group": _BIT, "remaining_ms": (0, 120000),
    "retries": _UINT,
}


def decode(line):
    parts = line.split(" ")
    if len(parts) < 2 or parts[0] != "XH09" or parts[1] not in ("D2F2", "D2F3", "D2F4"):
        raise ValueError("请选择装有 XH09 D2F2、D2F3 或 D2F4 测量固件的串口。")
    if len(parts) != 6 + len(_BOUNDS) - (parts[1] == "D2F2"):
        raise ValueError("双路角度回执字段数量与固件不符。")
    _, firmware, phase, reason, mode, ticket, *values = parts
    if mode in ELBOW_GOALS and firmware != "D2F4":
        raise ValueError("J2 往返仅支持 D2F4 固件。")
    if (phase not in (*_STAGES, "HELD", "IDLE", "FAULT")
            or not re.fullmatch("[A-Z][A-Z0-9_]{0,31}", reason)
            or mode not in ("LOCK", "NONE", *GOALS)
            or not re.fullmatch("[0-9a-f]{8}", ticket)):
        raise ValueError("双路角度回执标识无效。")
    s = {"firmware": firmware, "phase": phase, "reason": reason, "mode": mode, "ticket": ticket, "retries": None}
    for (key, (lo, hi)), value in zip(_BOUNDS.items(), values):
        if not re.fullmatch("-?[0-9]{1,10}", value):
            raise ValueError(f"回执 {key} 格式无效。")
        n = int(value)
        if key in _OPTIONAL and n == 32767:
            s[key] = None
        elif not lo <= n <= hi:
            raise ValueError(f"回执 {key} 越界。")
        else:
            s[key] = n * DEG if key in _ANGLES else n

    running = phase in _STAGES[:-1]
    if (s["steps"] > GOALS.get(mode, 0)
            or s["enabled"] != int(running or s["group"])
            or s["enabled"] and ticket == "00000000"
            or not s["group"] and s["remaining_ms"]
            or s["group"] and (phase in ("FAULT", "IDLE") or s["released"] is not None)):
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
    if phase not in _STAGES or previous is None and phase != "SETTLE":
        raise RuntimeError("启动或运动阶段异常。")
    goal = GOALS[mode]
    counts = (goal * 16384 + 5600) // 11200
    returning = phase in ("BACK", "WAIT_BACK", "DONE")
    if previous:
        # Both pauses exceed the 240 ms watchdog. The S90 reverse leg starts
        # at 2800 net steps, including its second motor settling interval.
        advance = _STAGES.index(phase) - _STAGES.index(previous["phase"])
        if (advance not in (0, 1)
                or (n - previous["steps"]) * (-1 if returning else 1) < 0):
            raise RuntimeError("往返阶段或脉冲进度异常。")
    sign = s["sign"]
    if mode in ELBOW_GOALS:
        # E5 may learn polarity during the outward leg or at the turnaround.
        # Never accept a reversal or let a later E5 overwrite a learned sign.
        prior_sign = previous["sign"] if previous else 0
        if (mode != "E5" and not elbow_sign
                or not sign and (returning or mode != "E5" or prior_sign)
                or sign and (elbow_sign not in (0, sign) or prior_sign not in (0, sign))):
            raise RuntimeError("J2 传感器方向缺失或与首次 5° 往返不符。")
    elif sign != int(returning):
        raise RuntimeError("J1 传感器方向异常。")
    if (phase in ("SETTLE", "WAIT_BACK", "DONE") and n
            or phase == "WAIT_OUT" and n != goal
            or s["target"] != (0 if returning else counts * DEG)
            or (s["final"] is not None) != (phase == "DONE")):
        raise RuntimeError("指令角或回位计数异常。")
    if returning:
        if (s["peak"] is None or abs(s["peak"] - counts * DEG) > 42 * DEG
                or s["unheld"] is None
                or previous["peak"] is not None and previous["peak"] != s["peak"]):
            raise RuntimeError("去程停稳读数缺失或异常。")
    elif s["peak"] is not None:
        raise RuntimeError("意外的去程停稳读数。")
