"""Check D2V15 replies against the requested preset and the board's STEP trajectory."""
import re

from .xh09_geometry import plan_circle, plan_line
from .xh09_presets import CIRCLE_EDGES

FIRMWARE = "D2V15"
PINS = "PINS EN1=1 STEP1=0 EN2=1 STEP2=0 W=0000 PWM=0"
PATTERN = re.compile(
    f"XH09 {FIRMWARE} "
    r"(IDLE|SETTLE|OUT|PAUSE|BACK|CIRCLE|LINE|HOLD|DONE) (\d{1,4}) (\d{1,4}) "
    r"(IDLE|RUN|DONE|STOP|INVALID|PINS|TIMEOUT|EXPIRED) (\d{1,6}) (\d{1,6}) 1 ([a-f0-9]{8}) "
    r"(\d{1,5}) (\d{1,5}) (-?\d{1,4}) (-?\d{1,4}) (\d{1,4}) (\d{1,4})"
    r" ([01]) (\d{1,6}) (\d{1,6}) ([01]) (\d{1,5}) ([0-3]) ([01])"
)


def decode(line):
    result = PATTERN.fullmatch(line)
    if not result:
        raise RuntimeError("板端身份、引脚或回执异常，请检查 XH09 与 USB 连接。")
    phase, n, m, why, lo, hi, ticket, i, total, j1, j2, e1, e2, ramp, first, last, held, ms, en, quint = result.groups()
    return dict(phase=phase, out=int(n), back=int(m), reason=why,
                min_us=int(lo), max_us=int(hi), ticket=ticket, index=int(i), total=int(total),
                j1=int(j1), j2=int(j2), edges1=int(e1), edges2=int(e2),
                smooth=ramp=="1", first_us=int(first), last_us=int(last),
                holding=held=="1", remaining_ms=int(ms), enabled=int(en), quintic=quint=="1")


def trajectory(action, params):
    if action == "test_line":
        d = params["distance"]
        plan = plan_line(d, params["angle"])
        if plan["frames"] != {10: 1220, 35: 2260}[d]:
            raise ValueError("直线预演长度异常。")
    elif action == "test_circle":
        r = params["radius"]
        plan = plan_circle(r, params["curve"] == "quintic")
        if plan["counts"][-1] != CIRCLE_EDGES[r]:
            raise ValueError("画圆预演脉冲数异常。")
    else:
        return None
    if (plan["positions"][0] != (0, 0) or plan["positions"][-1] != (0, 0)
            or plan["counts"][0] != (0, 0)
            or len(plan["positions"]) != plan["frames"] + 1
            or len(plan["counts"]) != plan["frames"] + 1):
        raise ValueError("预演轨迹未闭合。")
    return plan


def _check_path(data, previous, phase, plan):
    i = data["index"]
    if (data["phase"] not in ("SETTLE", phase, "HOLD", "DONE")
            or data["total"] != plan["frames"] or not previous["index"] <= i <= plan["frames"]
            or (data["phase"] == "SETTLE" and i)
            or (data["phase"] in ("HOLD", "DONE") and i != plan["frames"])
            or data["out"] or data["back"] or data["first_us"] or data["last_us"]
            or (data["j1"], data["j2"]) != plan["positions"][i]
            or (data["edges1"], data["edges2"]) != plan["counts"][i]):
        raise RuntimeError("轨迹、帧号或 STEP 计数与预演不符。")
    return i


def _check_joint(data, previous, leg, preset):
    n, m, count = data["out"], data["back"], preset.count
    phase = data["phase"]
    edges = (n+m, 0) if preset.axis == 1 else (0, n+m)
    if (data["total"] or data["index"] or data["j1"] or data["j2"]
            or (data["edges1"], data["edges2"]) != edges
            or not (previous["out"] <= n <= count and previous["back"] <= m <= n)
            or phase not in ("SETTLE", "OUT", "PAUSE", "BACK", "HOLD", "DONE")
            or (phase == "SETTLE" and n)
            or (phase in ("SETTLE", "OUT", "PAUSE") and m)
            or (phase in ("PAUSE", "BACK", "HOLD", "DONE") and n != count)
            or (leg and (m or phase in ("PAUSE", "BACK")))
            or (phase in ("HOLD", "DONE") and m != (0 if leg else count))):
        raise RuntimeError("分程方向、模式或 STEP 计数与预设不符。")
    if phase == "DONE" and not (
            preset.first_us <= data["first_us"] <= data["max_us"]
            and preset.last_us <= data["last_us"] <= data["max_us"]):
        raise RuntimeError("起步或停车段周期异常。")
    return n


def check_motion(data, previous, action, preset, plan, ticket):
    """Check every packet, not just the final counters. No timers or I/O here."""
    done = data["phase"] == "DONE"
    holding = preset.required_ms > 0
    enabled = 0 if done and not holding else preset.enabled
    if (data["ticket"] != ticket or data["holding"] != holding or data["enabled"] != enabled
            or data["smooth"] != (preset.curve != "flat")
            or data["quintic"] != (preset.curve == "quintic")
            or data["reason"] != ("DONE" if done else "RUN")
            or not 0 <= data["remaining_ms"] <= previous["remaining_ms"]):
        raise RuntimeError("动作编号、曲线、驱动或板端状态异常，原因 " + data["reason"])
    if plan is not None:
        count = _check_path(data, previous, "LINE" if action == "test_line" else "CIRCLE", plan)
    else:
        count = _check_joint(data, previous, action == "test_leg", preset)
    if count > 1 and not preset.minimum_us <= data["min_us"] <= data["max_us"]:
        raise RuntimeError("板端调度间隔异常。")
