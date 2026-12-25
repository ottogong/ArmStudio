"""XH09 dual encoder bench. Presets and observations only, without Qt or a serial port."""
from math import isfinite

from .d2f_protocol import ELBOW_GOALS, GOALS
from .descriptions import base_fields, choices
from .xh09_geometry import STEPS_PER_TURN


ID = "xh09_feedback"
ACTION = "test_j1_feedback"
MODES = {15: "S15", 45: "S45", 90: "S90"}
ELBOW_ID = "xh09_elbow_feedback"
ELBOW_ACTION = "test_j2_feedback"
ELBOW_MODES = {5: "E5", 15: "E15", 45: "E45"}
BUDGET_MS = {"S15": 11000, "S45": 20000, "S90": 34000,
             "E5": 8000, "E15": 11000, "E45": 13000}
_PERIOD_MS = {"S15": 4, "S45": 2.5, "S90": 2.5, "E5": 2.5, "E15": 4, "E45": 1.25}
_RAMP_MS = {"S15": 1000, "E5": 200, "E15": 1000}
DEG_PER_STEP = 360 / STEPS_PER_TURN
PHASES = {"SETTLE", "OUT", "WAIT_OUT", "BACK", "WAIT_BACK", "DONE"}


def presets():
    return {ACTION: {"angle": list(MODES)}}


def elbow_presets():
    return {ELBOW_ACTION: {"angle": list(ELBOW_MODES)}}


def _option(mode):
    # The selector is nominal. In particular, E5 travels 160 steps, about 5.143 degrees.
    plan = dict(mode=mode, pulses=GOALS[mode], degrees=GOALS[mode]*DEG_PER_STEP,
                profile="ramp" if mode in _RAMP_MS else "quintic", interval_ms=_PERIOD_MS[mode])
    if mode in _RAMP_MS:
        plan.update(accel_ms=_RAMP_MS[mode], decel_ms=_RAMP_MS[mode])
    return plan


def _capabilities(elbow):
    action, options = (ELBOW_ACTION, ELBOW_MODES) if elbow else (ACTION, MODES)
    prompt = "d2f_elbow_prompt" if elbow else "d2f_motion_prompt"
    axis = "J2" if elbow else "J1"
    modes = {
        "hold": dict(fields={}, confirmation=[dict(prompt="d2f_hold_prompt", field="confirmed")]),
        action: dict(fields={"angle": dict(choices(list(options), "deg"), label="degrees")},
                     confirmation=[dict(prompt=prompt, field="confirmed")],
                     hold="group", minimum_hold_ms={str(a): BUDGET_MS[m] for a, m in options.items()},
                     options={str(a): _option(m) for a, m in options.items()}),
    }
    return base_fields(
        dict(id=ELBOW_ID if elbow else ID, name=f"XH09 · {axis} · MT6701", kind="ESP32-S3",
             firmware="D2F4" if elbow else "D2F2 / D2F3 / D2F4", feedback_axis=axis,
             transport="USB UART", baud=115200, joints=["J1", "J2"], is_mock=False,
             actions=["hold", "release", "stop", action], observe_idle=True,
             hold_label="d2f_hold", diagnostic="mt6701_pair"),
        unit="deg", kind="hinge", sensors=["mt6701_pair"], preview=["axis"], modes=modes,
        state_fields={"phase": "", "remaining_ms": "ms"}, limits="d2f_elbow_limits" if elbow else "d2f_limits")


def capabilities():
    return _capabilities(False)


def elbow_capabilities():
    return _capabilities(True)


def _valid_choice(params, modes):
    return (type(params) is dict and set(params) == {"angle", "confirmed"}
            and params["confirmed"] is True and type(params["angle"]) is int
            and params["angle"] in modes)


def validate(action, params, holding):
    if action != ACTION or not _valid_choice(params, MODES):
        raise ValueError("只支持已确认的 J1 15°、45°、90° 一次往返。")
    if not holding:
        raise ValueError("请先双轴保持，等励磁稳定。")


def elbow_validate(action, params, holding):
    if action != ELBOW_ACTION or not _valid_choice(params, ELBOW_MODES):
        raise ValueError("只支持已确认的 J2 5°、15°、45° 一次往返。")
    if not holding:
        raise ValueError("请先双轴保持，等励磁稳定。")


def valid_sample(data):
    """Check measurement provenance even when the source is an imported JSONL file."""
    def angle(value, low, high):
        return type(value) in (int, float) and low <= value < high and isfinite(value)

    return (data.get("firmware") in ("D2F1", "D2F2", "D2F3", "D2F4")
            and isinstance(data.get("mode"), str) and isinstance(data.get("phase"), str)
            and (data.get("mode") not in ELBOW_GOALS or data["firmware"] == "D2F4")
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
    elbow = mode in ELBOW_GOALS
    options = ELBOW_MODES if elbow else MODES
    if (action != (ELBOW_ACTION if elbow else ACTION)
            or not isinstance(params, dict) or params.get("confirmed") is not True
            or mode not in GOALS or phase not in PHASES
            or ("angle" in params and (type(params["angle"]) is not int or options.get(params["angle"]) != mode))
            or data.get("reason") != ("DONE" if phase == "DONE" else "RUN")
            or type(steps) is not int or not 0 <= steps <= GOALS[mode]):
        return result
    # 'steps' counts down on the way back. Plot the cumulative number of rising edges.
    back = phase in ("BACK", "WAIT_BACK", "DONE")
    count = 2*GOALS[mode]-steps if back else steps
    if elbow:
        sign = data.get("sign")
        if type(sign) is not int or sign not in (-1, 0, 1) or not sign and (mode != "E5" or back):
            return result
        result["pulses"] = {"J1": 0, "J2": count}
        result["commanded_deg"] = {"J1": 0., "J2": 90. - steps * DEG_PER_STEP}
        if phase != "SETTLE":
            # J6 may turn either way. Before E5 discovers polarity, only
            # the magnitude of the outward travel is known.
            travel = data["delta"] if sign else abs(data["delta"])
            result.update(measured_deg={"J2": 90. - travel}, measurement_source="MT6701 · 90° − ΔJ2")
        return result
    result["pulses"] = {"J1": count, "J2": 0}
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
