"""U3 open-loop presets, feed geometry and commanded observations."""
from functools import lru_cache
from math import acos, atan2, cos, floor, radians, sin, tau

from .d2f_protocol import GOALS
from .descriptions import base_fields, choices, number
from .wg2_model import ANGLES, DIRECTIONS, GRIP_ACTIONS
from .xh09_geometry import STEPS_PER_TURN, plan_line


ID = "xh09_u3"
V2_ID = "xh09_u3_v2"
_IDS = {"U3V1": ID, "U3V2": V2_ID}
_BEARINGS = tuple(range(0, 360, 45))
_GRASP = (0, 180)
_J1 = (15, 45, 90)
_J2 = (5, 15, 45, 90)
_DISTANCES = (10, 35)
_LINES = {
    f"L{d}A{a}": (d, a) for d in _DISTANCES for a in range(360)
}
_LINES.update({f"G35A{a}": (35, a) for a in range(360)})
# Counts are rising edges / half-steps through the entire trip. E90 is
# 0 -> -1400 -> +1400 -> 0, i.e. 5600 edges at the elbow.
_TOTALS = {
    **{f"S{a}": (2 * GOALS[f"S{a}"], 0, 0) for a in _J1},
    **{f"E{a}": (0, 2 * GOALS[f"E{a}"], 0) for a in _J2},
    **{f"{d}{n}T2000": (0, 0, 2*n) for d in DIRECTIONS for n in ANGLES.values()},
    **{code: (0, 0, 0) for code in GRIP_ACTIONS.values()},
}
CODES = frozenset(_TOTALS) | {code for code, (_, a) in _LINES.items()
                              if a in (_GRASP if code.startswith("G") else _BEARINGS)}
V2_CODES = frozenset((*_TOTALS, *_LINES))
SUPPORTED = {"U3V1": CODES, "U3V2": V2_CODES}


def presets(firmware="U3V1"):
    full = firmware == "U3V2"
    return {
        "u3_line": {"distance": list(_DISTANCES), "bearing": list(range(360) if full else _BEARINGS)},
        "u3_grasp": {"bearing": list(range(360) if full else _GRASP)},
        "u3_j1": {"angle": list(_J1)},
        "u3_j2": {"angle": list(_J2)},
        "wg_wrist": {"direction": list(DIRECTIONS), "angle": list(ANGLES)},
        "wg_close": {},
        "wg_open": {},
    }


def capabilities(firmware="U3V1"):
    modes = {}
    for action, options in presets(firmware).items():
        fields = {}
        for key, values in options.items():
            unit = {"angle": "deg", "bearing": "deg", "distance": "mm"}.get(key, "")
            fields[key] = choices(values, unit)
            if key == "bearing" and firmware == "U3V2":
                fields[key] = number(0, 359, 0, "°", digits=0)
            if key == "angle":
                fields[key]["label"] = "degrees"
        modes[action] = {
            "fields": fields,
            "confirmation": [{"prompt": action + "_prompt", "field": "confirmed"}],
        }
    modes["u3_line"]["fields"]["bearing"]["default"] = 45
    if firmware == "U3V2":
        modes["u3_grasp"]["confirmation"][0]["prompt"] = "u3_empty_cycle_prompt"
    return base_fields(
        {
            "id": _IDS[firmware],
            "name": f"XH09 · J1 + J2 + J3 + MG90S ({firmware})",
            "kind": "ESP32-S3",
            "firmware": firmware,
            "transport": "USB UART",
            "baud": 115200,
            "joints": ["J1", "J2", "J3"],
            "drive_names": ["J1", "J2", "J3", "MG90S"],
            "is_mock": False,
            "actions": [*modes, "stop"],
            "manual_only": True,
            "observe_idle": True,
            "diagnostic": "u3",
            "outputs": {"MG90S": {"unit": "PWM ticks", "frequency_hz": 50, "level": 16}},
        },
        unit="deg",
        kind="hinge",
        sensors=[],
        preview=["axis"],
        modes=modes,
        state_fields={"phase": "", "code": "", "ms": "ms"},
        limits="u3_limits",
    )


def validate(action, params, holding, firmware="U3V1"):
    if (holding is not False or type(action) is not str or type(params) is not dict
            or params.get("confirmed") is not True):
        raise ValueError(f"{firmware} 仅支持驱动释放后逐次确认的操作。")
    fields = presets(firmware).get(action)
    if fields is None or set(params) != {"confirmed", *fields}:
        raise ValueError(f"{firmware} 动作或参数字段与预设不符。")
    for key, values in fields.items():
        valid_types = (int, float) if action == "wg_wrist" and key == "angle" else (type(values[0]),)
        if type(params[key]) not in valid_types or params[key] not in values:
            raise ValueError(f"{firmware} 参数 {key} 不在本动作的预设内。")


def code_for(action, params, firmware="U3V1"):
    validate(action, params, False, firmware)
    if action == "u3_line":
        return f"L{params['distance']}A{params['bearing']}"
    if action == "u3_grasp":
        return f"G35A{params['bearing']}"
    if action == "u3_j1":
        return f"S{params['angle']}"
    if action == "u3_j2":
        return f"E{params['angle']}"
    if action == "wg_wrist":
        return f"{params['direction']}{ANGLES[params['angle']]}T2000"
    return GRIP_ACTIONS[action]


@lru_cache(maxsize=16)
def _feed(distance, bearing):
    """Return immutable outward poses and round-trip counts, including alignment."""
    line = plan_line(distance, bearing)
    n = line["leg_frames"]
    dx, dy = distance*cos(radians(bearing)), distance*sin(radians(bearing))
    initial = radians((bearing + 90) % 180 - 90)
    poses = []
    cumulative = []
    half_steps = previous = 0
    for i in range(n + 1):
        # Compensate the continuous forearm heading before rounding. Using
        # quantized shoulder and elbow pulses here would cause spurious reversals.
        u = i / n
        s = u**3 * (10 + u * (-15 + 6*u))
        x, y = 300 + dx*s, 250 + dy*s
        j2 = acos((x*x + y*y - 300**2 - 250**2) / (2*300*250))
        j1 = atan2(y, x) - atan2(250*sin(j2), 300 + 250*cos(j2))
        j3 = initial - (j1 + j2 - tau/4)
        p3 = floor(abs(j3) * 4096 / tau + .5)
        if j3 < 0:
            p3 = -p3
        if abs(p3) > 1024 or (i and abs(p3 - previous) > 1):
            raise ValueError("U3 腕部角度或帧步长越界。")
        half_steps += abs(p3 - previous)
        previous = p3
        poses.append((*line["positions"][i], p3))
        cumulative.append((*line["counts"][i], half_steps))
    return tuple(poses), (*line["counts"][-1], 2*half_steps), tuple(cumulative)


def line_pose(code, index):
    """Signed pulse positions from the 0°, 90°, 0° start. Frame zero is aligned."""
    if type(code) is not str or code not in _LINES:
        raise ValueError("未知的 U3 进夹预设。")
    poses = _feed(*_LINES[code])[0]
    if type(index) is not int or not 0 <= index < len(poses):
        raise ValueError("U3 进夹帧号超出范围。")
    return poses[index]


def outbound_counts(code, index):
    """Count all edges through this outward frame, including mid-feed reversals."""
    line_pose(code, index)
    return _feed(*_LINES[code])[2][index]


def expected_counts(code):
    if type(code) is not str or code not in V2_CODES:
        raise ValueError("未知的 U3 动作。")
    if code in _LINES:
        return _feed(*_LINES[code])[1]
    return _TOTALS[code]


def feed_preview(action, params, firmware="U3V1"):
    """Coordinates in S4 table millimetres, J3 command in degrees."""
    code = code_for(action, dict(params, confirmed=True), firmware)
    distance, bearing = _LINES[code]
    frames = 480 if distance == 10 else 1000
    return (300 + distance*cos(radians(bearing)), 100 + distance*sin(radians(bearing)),
            line_pose(code, 0)[2]*360/4096, line_pose(code, frames)[2]*360/4096)


def observation(action, params, data, firmware="U3V1"):
    result = dict(commanded_deg={}, measured_deg={}, pulses={}, aligned=False,
                  measurement_source="", sample_time_s=None)
    # Reconnecting to a previous DONE frame must not start a fresh trace.
    if (not action or data.get("firmware") != firmware
            or data.get("code") != code_for(action, params, firmware)):
        return result
    result["sample_time_s"] = data["ms"] / 1000.0
    result["commanded_deg"] = {
        "J1": data["p1"] * 360 / STEPS_PER_TURN,
        "J2": 90 + data["p2"] * 360 / STEPS_PER_TURN,
        "J3": data["p3"] * 360 / 4096,
    }
    result["pulses"] = {"J1": data["n1"], "J2": data["n2"], "J3": data["n3"]}
    return result
