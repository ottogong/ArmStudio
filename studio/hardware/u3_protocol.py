"""U3V1 open-loop UART frames and one-shot progress checks. No I/O."""
import re

from . import u3_model as model

_FRAME = re.compile(
    r"XH09 U3V1 ([A-Z]{2,8}) ([A-Z0-9]{1,12}) ([0-9a-f]{8}) "
    + r"(0|-?[1-9][0-9]{0,4}) " * 3
    + r"(0|[1-9][0-9]{0,4}) " * 7
    + r"([A-Z_]{1,24})"
)
_POS = ("p1", "p2", "p3")
_COUNTS = ("n1", "n2", "n3")
_FIELDS = (*_POS, *_COUNTS, "pwm", "index", "ms", "enabled")
_SERVO = {"CLOSE16": "CLOSE", "RELEASE16": "OPEN"}
_LINE = ("SETTLE", "ALIGN", "FEED", "WAIT", "CLOSE", "OPEN", "BACK", "HOME", "HOLD")
_AXIS = ("SETTLE", "OUT", "WAIT", "BACK", "HOME", "HOLD")


def _line(code, phase, pos, counts, total, index, enabled):
    grasp = code.startswith("G")
    last = 480 if code.startswith("L10") else 1000
    servo = phase in ("CLOSE", "OPEN")
    if (phase not in _LINE or index > last or (servo and not grasp)
            or enabled != (15 if servo else 7)):
        return False
    if phase in ("SETTLE", "HOLD"):
        return index == 0 and pos == (0, 0, 0) and counts == ((0, 0, 0) if phase == "SETTLE" else total)
    if phase in ("ALIGN", "HOME"):
        wrist = model.line_pose(code, 0)[2]
        if index or pos[:2] != (0, 0) or not min(0, wrist) <= pos[2] <= max(0, wrist):
            return False
        other = (0, 0, abs(pos[2]))
        return counts == (other if phase == "ALIGN" else tuple(t - n for t, n in zip(total, other)))
    if pos != model.line_pose(code, index):
        return False
    # U3V1's 16 tables have no reversals WITHIN the feed. J3 may reverse
    # between alignment and feed, so abs(p3) alone would undercount.
    start = model.line_pose(code, 0)
    outbound = tuple(abs(a) + abs(b - a) for a, b in zip(start, pos))
    if phase == "BACK":
        return counts == tuple(t - n for t, n in zip(total, outbound))
    return counts == outbound and (phase == "FEED" or index == last)


def _axis(code, phase, pos, counts, total, enabled):
    if phase not in _AXIS or enabled != (4 if code.startswith(("A", "B")) else 3):
        return False
    axis = 0 if code.startswith("S") else 1 if code.startswith("E") else 2
    n, limit = counts[axis], total[axis]
    if phase == "SETTLE":
        return not n
    if phase == "HOLD":
        return n == limit and not pos[axis]
    if code == "E90":
        # Relative to 90 degrees, go to -45, then +45, then home.
        d = limit // 4
        target = -n if n <= d else n - 2*d if n <= 3*d else limit - n
        return pos[axis] == target and {
            "OUT": n <= d, "WAIT": n in (d, 3*d), "BACK": d <= n <= 3*d, "HOME": n >= 3*d,
        }.get(phase, False)
    sign = -1 if code.startswith(("B", "E")) else 1
    return pos[axis] == sign * min(n, limit - n) and {
        "OUT": n <= limit//2, "WAIT": n == limit//2, "BACK": n >= limit//2,
    }.get(phase, False)


def _valid(phase, code, ticket, fields, reason):
    pos, counts = fields[:3], fields[3:6]
    pwm, index, ms, enabled = fields[6:]
    if code == "NONE":
        return (not any(fields) and ticket == "00000000"
                and ((phase == "IDLE" and reason == "IDLE") or phase == "FAULT"))
    if code not in model.CODES or not int(ticket, 16) % 2:
        return False
    if phase == "FAULT":
        # Report the original board fault even when its cause was a bad count.
        return not (pwm or enabled)
    if phase == "ARM":
        return not any(fields) and reason == "READY"
    total = model.expected_counts(code)
    if ms > 40000 or any(abs(p) > min(n, t - n) or (n - p) % 2
                         for p, n, t in zip(pos, counts, total)):
        return False
    if phase == "DONE":
        return (reason == "DONE" and counts == total and not any(pos)
                and not (pwm or enabled or index) and ms > 0)
    if reason != "RUN" or (pwm and (phase not in ("CLOSE", "OPEN") or not 860 <= pwm <= 1352)):
        return False
    if code.startswith(("L", "G")):
        return _line(code, phase, pos, counts, total, index, enabled)
    if index:
        return False
    if code in _SERVO:
        return enabled == 8 and phase == _SERVO[code]
    return _axis(code, phase, pos, counts, total, enabled)


def decode(line: str) -> dict:
    match = _FRAME.fullmatch(line)
    if not match:
        raise ValueError("请核对 XH09 U3V1 固件与串口回执格式。")
    phase, code, ticket, *raw, reason = match.groups()
    fields = tuple(map(int, raw))
    if not _valid(phase, code, ticket, fields, reason):
        raise ValueError("U3V1 阶段、票号、计数、几何帧或输出与预设不一致。")
    return dict(zip(_FIELDS, fields), firmware="U3V1", phase=phase, code=code, ticket=ticket,
                reason=reason, holding=False)


def _rank(row):
    code, phase = row["code"], row["phase"]
    if code.startswith(("G", "L")):
        return _LINE.index(phase)
    if code in _SERVO:
        return 0
    if code == "E90" and phase == "WAIT" and row["n2"] > model.expected_counts(code)[1] // 2:
        return _AXIS.index("BACK") + .5
    return _AXIS.index(phase)


def check_motion(previous, data):
    """Sampling can skip stages. Never allow time, progress or a ticket to rewind."""
    phase, before = data["phase"], previous["phase"]
    if data["code"] != previous["code"] or data["ticket"] != previous["ticket"]:
        raise ValueError("U3V1 动作或票号改变。")
    if phase in ("IDLE", "ARM", "FAULT") or before in ("IDLE", "FAULT", "DONE"):
        raise ValueError("U3V1 运动状态异常。")
    if before == "ARM":
        if phase == "DONE":
            raise ValueError("U3V1 未收到动作执行回执。")
        return
    # A final tick 250 us after the last K may freeze the same integer ms.
    if data["ms"] < previous["ms"] or (phase != "DONE" and data["ms"] == previous["ms"]):
        raise ValueError("U3V1 动作计时停滞或回退。")
    for p, n in zip(_POS, _COUNTS):
        if data[n] - previous[n] < abs(data[p] - previous[p]):
            raise ValueError("U3V1 累计脉冲回退或不足。")
    if phase == "DONE":
        return
    if _rank(data) < _rank(previous):
        raise ValueError("U3V1 动作阶段回退。")
    if phase == before:
        if ((phase == "FEED" and data["index"] < previous["index"])
                or (phase == "BACK" and data["index"] > previous["index"])):
            raise ValueError("U3V1 几何帧顺序异常。")
        if data["pwm"] and previous["pwm"]:
            delta = data["pwm"] - previous["pwm"]
            if (phase == "CLOSE" and delta > 0) or (phase == "OPEN" and delta < 0):
                raise ValueError("U3V1 夹爪 PWM 方向异常。")
