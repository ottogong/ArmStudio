"""WG2 UART frames and per-ticket transitions. No device access."""
import re

from .wg2_model import GRIP, WRIST

_FRAME = re.compile(
    r"XH09 WG2 (IDLE|ARM|OUT|TURN|BACK|SERVO|DONE|FAULT) ([A-Z0-9]{1,10}) ([0-9a-f]{8}) "
    r"(0|-?[1-9][0-9]{0,3}) (0|[1-9][0-9]{0,3}) (0|[1-9][0-9]{0,3}) "
    r"(0|[1-9][0-9]{0,6}) ([A-Z]+)"
)
_FAULTS = {"PINS", "EXPIRED", "TIMEOUT", "PWM", "COUNT", "LIMIT", "PROFILE", "STOP", "COMMAND", "FORMAT"}
_STAGES = ("OUT", "TURN", "BACK", "DONE")


def decode(line: str) -> dict:
    match = _FRAME.fullmatch(line)
    if not match:
        raise ValueError("请核对 XH09 WG2 固件与串口回执格式。")
    phase, code, ticket, pos, steps, pwm, ms, reason = match.groups()
    pos, steps, pwm, ms = map(int, (pos, steps, pwm, ms))
    if code == "NONE":
        valid = phase in ("IDLE", "FAULT") and ticket == "00000000" and not (pos or steps or pwm or ms)
    else:
        valid = (code in WRIST or code in GRIP) and int(ticket, 16) % 2 == 1 and phase != "IDLE"
    if phase == "FAULT":
        valid = valid and reason in _FAULTS and not pwm and abs(pos) <= 1024 and steps <= 2048
    else:
        valid = valid and ms < 22000 and reason == {
            "ARM": "READY", "IDLE": "IDLE", "DONE": "DONE"}.get(phase, "RUN")
        if phase == "ARM":
            valid = valid and not (pos or steps or pwm or ms)
        elif code in WRIST:
            goal = WRIST[code]
            n = abs(goal)
            valid = (valid and not pwm and pos == (1 if goal > 0 else -1) * min(steps, 2*n - steps)
                     and {"OUT": steps < n, "TURN": steps == n, "BACK": n < steps <= 2*n,
                          "DONE": steps == 2*n}.get(phase, False))
        elif code in GRIP:
            lo, hi = sorted(GRIP[code])
            valid = (valid and not (pos or steps) and
                     ((phase == "SERVO" and lo <= pwm <= hi) or (phase == "DONE" and not pwm)))
    if not valid:
        raise ValueError("WG2 阶段、票号、计数或 PWM 回读与预设不一致。")
    enabled = 1 if phase in ("OUT", "TURN", "BACK") else 2 if phase == "SERVO" else 0
    return {"firmware": "WG2", "phase": phase, "code": code, "ticket": ticket, "pos": pos,
            "steps": steps, "pwm": pwm, "ms": ms, "reason": reason, "enabled": enabled, "holding": False}


def check_motion(previous, data):
    """GO starts at rest. Each active sample is tied to the same ARM ticket."""
    code, phase, before = data["code"], data["phase"], previous["phase"]
    if code != previous["code"] or data["ticket"] != previous["ticket"]:
        raise ValueError("WG2 动作或票号改变。")
    if before == "ARM":
        if code in WRIST:
            valid = phase == "OUT" and not data["steps"]
        else:
            valid = phase == "SERVO" and data["pwm"] == GRIP[code][0]
    elif data["ms"] <= previous["ms"]:
        raise ValueError("WG2 动作计时停滞或回退。")
    elif code in WRIST:
        valid = (phase in _STAGES and before in _STAGES and
                 _STAGES.index(phase) - _STAGES.index(before) in (0, 1)
                 and data["steps"] >= previous["steps"])
    else:
        start, target = GRIP[code]
        valid = before == "SERVO" and (
            (phase == "SERVO" and (data["pwm"] - previous["pwm"]) * (target - start) >= 0)
            or (phase == "DONE" and previous["pwm"] == target))
    if not valid:
        raise ValueError("WG2 动作阶段、半步或夹爪 PWM 异常，未确认完整动作。")
