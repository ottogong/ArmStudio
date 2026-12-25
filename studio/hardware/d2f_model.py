"""XH09 dual encoder bench. Presets and observations only, without Qt or a serial port."""
from math import isfinite

from .descriptions import base_fields, choices
from .d2f_protocol import GOALS
from .xh09_geometry import STEPS_PER_TURN


ID = "xh09_feedback"
ACTION = "test_j1_feedback"
MODES = {15: "S15", 45: "S45", 90: "S90"}
BUDGET_MS = {"S15": 11000, "S45": 20000, "S90": 34000}
DEG_PER_STEP = 360 / STEPS_PER_TURN
PHASES = {"SETTLE", "OUT", "WAIT_OUT", "BACK", "WAIT_BACK", "DONE"}


def presets():
    return {ACTION: {"angle": list(MODES)}}


def capabilities():
    modes = {
        "hold": dict(fields={}, confirmation=[dict(prompt="d2f_hold_prompt", field="confirmed")]),
        ACTION: dict(fields={"angle": dict(choices(list(MODES), "deg"), label="degrees")},
                     confirmation=[dict(prompt="d2f_motion_prompt", field="confirmed")],
                     hold="group", minimum_hold_ms={str(a): BUDGET_MS[m] for a, m in MODES.items()},
                     options={str(a): dict(mode=m, pulses=GOALS[m], degrees=GOALS[m]*DEG_PER_STEP,
                                           profile="ramp" if a == 15 else "quintic",
                                           interval_ms=4 if a == 15 else 2.5) for a, m in MODES.items()}),
    }
    return base_fields(
        dict(id=ID, name="XH09 · MT6701", kind="ESP32-S3", firmware="D2F2 / D2F3",
             transport="USB UART", baud=115200, joints=["J1", "J2"], is_mock=False,
             actions=["hold", "release", "stop", ACTION], observe_idle=True,
             hold_label="d2f_hold", diagnostic="mt6701_pair"),
        unit="deg", kind="hinge", sensors=["mt6701_pair"], preview=["axis"], modes=modes,
        state_fields={"phase": "", "remaining_ms": "ms"}, limits="d2f_limits")


def validate(action, params, holding):
    if (action != ACTION or type(params) is not dict or set(params) != {"angle", "confirmed"}
            or params["confirmed"] is not True or type(params["angle"]) is not int
            or params["angle"] not in MODES):
        raise ValueError("只支持已确认的 J1 15°、45°、90° 一次往返。")
    if not holding:
        raise ValueError("请先双轴保持，等励磁稳定。")


def valid_sample(data):
    """Check measurement provenance even when the source is an imported JSONL file."""
    def angle(value, low, high):
        return type(value) in (int, float) and low <= value < high and isfinite(value)

    return (data.get("firmware") in ("D2F1", "D2F2", "D2F3")
            and data.get("pins_ok") == 1 and type(data.get("seq")) is int and data["seq"] > 0
            and type(data.get("age_ms")) is int and 0 <= data["age_ms"] < 35
            and angle(data.get("j1"), 0, 360) and angle(data.get("j2"), 0, 360)
            and angle(data.get("delta"), -180, 180) and angle(data.get("drift"), -180, 180)
            and all(x is None or angle(x, -180, 180) for x in
                    (data.get("peak"), data.get("final"), data.get("unheld"), data.get("released"))))


def observation(action, params, data):
    # The serial link carries latest sensor samples, not simultaneous STEP/angle timestamps.
    result = dict(commanded_deg={}, measured_deg={}, pulses={}, aligned=False, measurement_source="",
                  sensor_deg={})
    mode, phase = data.get("mode"), data.get("phase")
    steps = data.get("steps")
    if not valid_sample(data):
        return result
    if phase in (*PHASES, "IDLE", "HELD") and data.get("reason") in ("RUN", "IDLE", "HELD", "DONE"):
        result["sensor_deg"] = {"J1": data["j1"], "J2": data["j2"]}
    if (action != ACTION or not isinstance(params, dict) or params.get("confirmed") is not True
            or mode not in GOALS or phase not in PHASES
            or ("angle" in params and MODES.get(params["angle"]) != mode)
            or data.get("reason") != ("DONE" if phase == "DONE" else "RUN")
            or type(steps) is not int or not 0 <= steps <= GOALS[mode]):
        return result
    # 'steps' counts down on the way back. Plot the cumulative number of rising edges.
    back = phase in ("BACK", "WAIT_BACK", "DONE")
    result["pulses"] = {"J1": 2*GOALS[mode]-steps if back else steps, "J2": 0}
    result["commanded_deg"] = {"J1": steps * DEG_PER_STEP, "J2": 90.}
    if phase != "SETTLE":
        # J5 increases on an outward move on this assembly. Old short runs determined
        # their sign at the turnaround. No absolute calibration is inferred for J6.
        result.update(measured_deg={"J1": data["delta"]}, measurement_source="MT6701 · ΔJ1")
    return result


def result_values(data):
    """Plateau and return values are latched on the board, independent of host poll timing."""
    goal = GOALS.get(data.get("mode"))
    peak = data.get("peak")
    return dict(peak=peak, deviation=None if peak is None or not goal else peak-goal*DEG_PER_STEP,
                final=data.get("final"), released=data.get("released"), unheld=data.get("unheld"))
