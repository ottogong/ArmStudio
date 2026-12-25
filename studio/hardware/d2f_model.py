"""XH09 dual encoder bench. Presets and observations only, without Qt or a serial port."""
from math import isfinite

from .d2f_protocol import ELBOW_FIRMWARES, ELBOW_GOALS, FIRMWARES, GOALS, SPAN_FIRMWARES, stages, valid_steps
from .descriptions import base_fields, choices
from .xh09_geometry import STEPS_PER_TURN


ID = "xh09_feedback"
ACTION = "test_j1_feedback"
MODES = {15: "S15", 45: "S45", 90: "S90"}
ELBOW_ID = "xh09_elbow_feedback"
ELBOW_ACTION = "test_j2_feedback"
ELBOW_MODES = {5: "E5", 15: "E15", 45: "E45", 90: "E90"}
BUDGET_MS = {"S15": 11000, "S45": 20000, "S90": 34000,
             "E5": 8000, "E15": 11000, "E45": 20000, "E90": 36000}
_PERIOD_MS = {"S15": 4, "S45": 2.5, "S90": 2.5, "E5": 2.5, "E15": 4, "E45": 2.5, "E90": 2.5}
_RAMP_MS = {"S15": 1000, "E5": 200, "E15": 1000}
DEG_PER_STEP = 360 / STEPS_PER_TURN


def presets():
    return {ACTION: {"angle": list(MODES)}}


def elbow_presets():
    return {ELBOW_ACTION: {"angle": list(ELBOW_MODES)}}


def budget_ms(mode, firmware):
    """D2F5 lengthens E45 without changing its UART command or pulse count."""
    if mode == "E45" and firmware == "D2F4":
        return 13000
    return 12000 if mode == "LOCK" else BUDGET_MS[mode]


def _option(mode, firmware):
    # The selector is nominal. In particular, E5 travels 160 steps, about 5.143 degrees.
    period = 1.25 if mode == "E45" and firmware == "D2F4" else _PERIOD_MS[mode]
    plan = dict(mode=mode, pulses=GOALS[mode], degrees=GOALS[mode]*360/STEPS_PER_TURN,
                profile="ramp" if mode in _RAMP_MS else "quintic", interval_ms=period)
    if mode in _RAMP_MS:
        plan.update(accel_ms=_RAMP_MS[mode], decel_ms=_RAMP_MS[mode])
    if mode == "E90":
        plan.update(supported=not firmware or firmware in SPAN_FIRMWARES, steps_per_leg=[1400, 2800, 1400],
                    waypoints_deg=[90, 45, 135, 90])
    return plan


def _capabilities(elbow, firmware=None):
    action, options = (ELBOW_ACTION, ELBOW_MODES) if elbow else (ACTION, MODES)
    prompt = "d2f_elbow_prompt" if elbow else "d2f_motion_prompt"
    axis = "J2" if elbow else "J1"
    modes = {
        "hold": dict(fields={}, confirmation=[dict(prompt="d2f_hold_prompt", field="confirmed")]),
        action: dict(fields={"angle": dict(choices(list(options), "deg"), label="degrees")},
                     confirmation=[dict(prompt=prompt, field="confirmed")],
                     hold="group", minimum_hold_ms={str(a): budget_ms(m, firmware) for a, m in options.items()},
                     options={str(a): _option(m, firmware) for a, m in options.items()}),
    }
    return base_fields(
        dict(id=ELBOW_ID if elbow else ID, name=f"XH09 · {axis} · MT6701", kind="ESP32-S3",
             firmware=firmware or " / ".join(ELBOW_FIRMWARES if elbow else FIRMWARES), feedback_axis=axis,
             transport="USB UART", baud=115200, joints=["J1", "J2"], is_mock=False,
             actions=["hold", "release", "stop", action], observe_idle=True,
             hold_label="d2f_hold", diagnostic="mt6701_pair"),
        unit="deg", kind="hinge", sensors=["mt6701_pair"], preview=["axis"], modes=modes,
        state_fields={"phase": "", "remaining_ms": "ms"}, limits="d2f_elbow_limits" if elbow else "d2f_limits")


def capabilities():
    return _capabilities(False)


def elbow_capabilities(firmware=None):
    """Use the latest preview offline and the actual firmware timings once connected."""
    if firmware and firmware not in ELBOW_FIRMWARES:
        raise ValueError("J2 往返仅支持 D2F4 至 D2F7 固件。")
    return _capabilities(True, firmware)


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
        raise ValueError("只支持已确认的 J2 5°、15°、45° 往返或 90° 跨度往返。")
    if not holding:
        raise ValueError("请先双轴保持，等励磁稳定。")


def _angle(value, low, high):
    return type(value) in (int, float) and low <= value < high and isfinite(value)


def valid_sample(data):
    """Check measurement provenance even when the source is an imported JSONL file."""
    if data.get("firmware") == "D2F7":
        # D2F7 reports the command independently of either sensor. Validate
        # each channel separately when building the observation.
        return (isinstance(data.get("mode"), str) and isinstance(data.get("phase"), str)
                and data.get("pins_ok") == 1)
    return (data.get("firmware") in ("D2F1", *FIRMWARES)
            and isinstance(data.get("mode"), str) and isinstance(data.get("phase"), str)
            and (data.get("mode") not in ELBOW_GOALS or data["firmware"] in ELBOW_FIRMWARES)
            and (data["mode"] != "E90" or data["firmware"] in SPAN_FIRMWARES)
            and data.get("pins_ok") == 1 and type(data.get("seq")) is int and data["seq"] > 0
            and type(data.get("age_ms")) is int and 0 <= data["age_ms"] < 35
            and _angle(data.get("j1"), 0, 360) and _angle(data.get("j2"), 0, 360)
            and _angle(data.get("delta"), -180, 180) and _angle(data.get("drift"), -180, 180)
            and all(x is None or _angle(x, -180, 180) for x in
                    (data.get("peak"), data.get("final"), data.get("unheld"), data.get("released"))))


def observation(action, params, data):
    # The serial link carries latest sensor samples, not simultaneous STEP/angle timestamps.
    result = dict(commanded_deg={}, measured_deg={}, pulses={}, aligned=False, measurement_source="",
                  sensor_deg={})
    mode, phase = data.get("mode"), data.get("phase")
    steps = data.get("steps")
    if not valid_sample(data):
        return result
    phases = stages(mode)
    if phase in (*phases, "IDLE", "HELD") and data.get("reason") in ("RUN", "IDLE", "HELD", "DONE"):
        result["sensor_deg"] = {key.upper(): data[key] for key in ("j1", "j2")
                                if _angle(data.get(key), 0, 360) and not data.get(key + "_error")}
    elbow = mode in ELBOW_GOALS
    options = ELBOW_MODES if elbow else MODES
    if (action != (ELBOW_ACTION if elbow else ACTION)
            or not isinstance(params, dict) or params.get("confirmed") is not True
            or mode not in GOALS or phase not in phases
            or ("angle" in params and (type(params["angle"]) is not int or options.get(params["angle"]) != mode))
            or data.get("reason") != ("DONE" if phase == "DONE" else "RUN")
            or not valid_steps(mode, phase, steps)):
        return result
    # 'steps' counts down on the way back. Plot the cumulative number of rising edges.
    back = phase in ("BACK", "WAIT_BACK", "DONE")
    if mode == "E90":
        # 0 -> +1400 -> -1400 -> 0 net. Travel stays monotonic across both turns.
        count = (5600 + steps if phase in ("CENTER", "WAIT_CENTER", "DONE")
                 else 2800 - steps if back else steps)
    else:
        count = 2*GOALS[mode]-steps if back else steps
    measured = phase != "SETTLE" and _angle(data.get("delta"), -180, 180)
    if elbow:
        sign = data.get("sign")
        if type(sign) is not int or sign not in (-1, 0, 1) or not sign and (mode != "E5" or back):
            return result
        result["pulses"] = {"J1": 0, "J2": count}
        result["commanded_deg"] = {"J1": 0., "J2": 90. - steps * DEG_PER_STEP}
        if measured and "J2" in result["sensor_deg"]:
            # J6 may turn either way. Before E5 discovers polarity, only
            # the magnitude of the outward travel is known.
            travel = data["delta"] if sign else abs(data["delta"])
            result.update(measured_deg={"J2": 90. - travel}, measurement_source="MT6701 · 90° − ΔJ2")
        return result
    result["pulses"] = {"J1": count, "J2": 0}
    result["commanded_deg"] = {"J1": steps * DEG_PER_STEP, "J2": 90.}
    if measured and "J1" in result["sensor_deg"]:
        # J5 increases on an outward move on this assembly. Old short runs determined
        # their sign at the turnaround. No absolute calibration is inferred for J6.
        result.update(measured_deg={"J1": data["delta"]}, measurement_source="MT6701 · ΔJ1")
    return result


def result_values(data):
    """Plateau and return values are latched on the board, independent of host poll timing."""
    goal = GOALS.get(data.get("mode"))
    peak = data.get("peak")
    return dict(peak=peak, deviation=None if peak is None or not goal else peak-goal*360/STEPS_PER_TURN,
                final=data.get("final"), released=data.get("released"), unheld=data.get("unheld"))
