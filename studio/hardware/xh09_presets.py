"""XH09 D2V15 preset catalogue and pure validation, independent of USB and Qt."""
import math
from dataclasses import dataclass

CIRCLE_EDGES = {5: (120, 186), 8: (192, 296), 100: (2436, 3970)}
SWEEP_STEPS = {15: 467, 90: 2800}
QUINTIC_PERIODS = (10, 6, 4)
MIN_RUN_MS = 7000
LONG_RUN_MS = 9000
# Quintic 90° leg presets: protocol token, minimum hold remaining, first/last interval.
LEG_QUINTIC = {
    4:   ("QUINT",   23000, 251000),
    3:   ("QUINT3",  18000, 188250),
    2.5: ("QUINT25", 16000, 156750),
    2:   ("QUINT2",  13000, 125250),
    1.5: ("QUINT15", 10000,  94250),
}

# J2 preset counts and periods (ms), with first/last quintic intervals (us).
ELBOW_QUINTIC = {
    160: {10: 98750, 6: 59000, 4: 39500, 3: 29750, 2.5: 24750},
    1400: {4: 159500, 3: 119750, 2.5: 99750, 2: 79750, 1.5: 59750, 1.25: 49750},
}


def elbow_timing(count, quintic, period_ms):
    if (type(count) is not int or count not in ELBOW_QUINTIC or type(quintic) is not bool
            or type(period_ms) not in (int, float) or period_ms not in ELBOW_QUINTIC[count]):
        raise ValueError("J2 往返的脉冲数、曲线或间隔不属于测试预设。")
    period_us = int(period_ms * 1000)
    ramp_ms = 0 if quintic else (200 if count == 160 else 1000)
    leg_us = count * period_us * 15 // 8 if quintic else count * period_us + ramp_ms * 1000
    trip_us = 2 * leg_us + 1655000
    required_ms = ((trip_us + 1200000 + 999999) // 1000000) * 1000
    return dict(period_us=period_us, ramp_ms=ramp_ms, decel_ms=ramp_ms,
                leg_us=leg_us, round_trip_us=trip_us, required_ms=required_ms)


def required_hold_ms(quintic, period_ms):
    return LONG_RUN_MS if quintic and period_ms == 10 else MIN_RUN_MS


def leg_required_ms(quintic, period_ms=4):
    if (type(quintic) is not bool or type(period_ms) not in (int, float)
            or period_ms not in LEG_QUINTIC or (not quintic and period_ms != 4)):
        raise ValueError("90° 分程仅支持五次 4、3、2.5、2、1.5 ms 和梯形 4 ms。")
    return LEG_QUINTIC[period_ms][1] if quintic else 14000


def first_interval_us(period_us, ramp_us=200000):
    """Nearest 250 us ticks at the first two half-step crossings from rest."""
    t1 = round(math.sqrt(period_us * ramp_us) / 250)
    t2 = round(math.sqrt(3 * period_us * ramp_us) / 250)
    return (t2 - t1) * 250


def presets():
    """Independent UI choices. Only validated combinations are executable."""
    return {
        "test_joint": dict(axis=[1, 2], direction=["A", "B"], count=[32, 64, 96, 155],
                           period_ms=[12, 10, 8, 6, 4], curve=["ramp", "flat", "quintic"],
                           both=[False, True]),
        "test_leg": dict(direction=["A", "B"], period_ms=list(LEG_QUINTIC), curve=["quintic", "ramp"]),
        "test_elbow": dict(count=list(ELBOW_QUINTIC), period_ms=sorted(
            set().union(*ELBOW_QUINTIC.values()), reverse=True), curve=["ramp", "quintic"]),
        "test_line": dict(angle=list(range(360)), distance=[10, 35]),
        "test_sweep": dict(degrees=list(SWEEP_STEPS)),
        "test_circle": dict(radius=list(CIRCLE_EDGES), curve=["quintic", "flat"], mounted=[False, True]),
    }


@dataclass(frozen=True)
class Preset:
    """One canonical PREP payload and the bounds for checking its replies."""
    command: str
    enabled: int
    timeout_s: float
    curve: str
    minimum_us: int
    required_ms: int = 0
    fresh_hold: bool = False
    leg_direction: str = "A"
    axis: int = 0
    count: int = 0
    first_us: int = 0
    last_us: int = 0


def _check_fields(action, params):
    fields = presets().get(action) if type(action) is str else None
    if not fields or type(params) is not dict:
        raise ValueError("未知 D2V15 预设或参数类型错误。")
    fields["confirmed"] = [True]
    if action == "test_circle" and params.get("radius") == 100:
        fields["large_confirmed"] = [True]
    if params.keys() != fields.keys():
        raise ValueError("请核对预设字段和当次确认。需要 " + ", ".join(fields))
    for key, choices in fields.items():
        value = params[key]
        types = (type(choices[0]),)
        if key == "period_ms" and action != "test_joint":
            types = (int, float)
        if type(value) not in types or value not in choices:
            raise ValueError(f"{key} 不属于有效预设或未确认。")


def validate(action, params, holding):
    """Reject extra keys, coercions, stale hold state and unsupported combinations."""
    prepare_preset(action, params, holding)


def prepare_preset(action, params, holding):
    _check_fields(action, params)
    p = params
    fresh = action in ("test_line", "test_leg", "test_elbow")
    if p.get("both", fresh) is not holding:
        raise ValueError("双轴保持状态与预设不符，请核对后再确认。")
    if action == "test_line":
        return Preset(f"BOTH LINE {p['distance']} {p['angle']} CLEAR", 3, 8.7, "quintic", 2500,
                      LONG_RUN_MS, fresh_hold=True)
    if action == "test_sweep":
        degrees = p["degrees"]
        first = first_interval_us(4000, 1000000)
        return Preset(f"SWEEP {degrees} CLEAR", 3, 30.2 if degrees == 90 else 9.2, "ramp", 4000,
                      axis=1, count=SWEEP_STEPS[degrees], first_us=first, last_us=first)

    curve = p["curve"]
    quintic = curve == "quintic"
    if action == "test_circle":
        radius = p["radius"]
        large = radius == 100
        if large and not quintic:
            raise ValueError("100 mm 半径仅允许五次曲线。")
        command = f"ARC {'QUINT ' if quintic else ''}{radius}" + (" CLEAR" if large else "")
        return Preset(command, 3, 30.2 if large else 9.2, curve,
                      2000 if large else (8000 if quintic else 12500))

    period = p["period_ms"]
    us = int(period * 1000)
    if action == "test_leg":
        required = leg_required_ms(quintic, period)
        token, _, first = LEG_QUINTIC[period]
        if not quintic:
            token = "RAMP"
            first = first_interval_us(us, 1000000)
        return Preset(f"BOTH LEG {token} {p['direction']} CLEAR", 3, (required-300)/1000, curve, us,
                      required, True, p["direction"], axis=1, count=2800, first_us=first, last_us=first)

    count = p["count"]
    if action == "test_elbow":
        timing = elbow_timing(count, quintic, period)
        required = timing["required_ms"]
        first = ELBOW_QUINTIC[count][period] if quintic else first_interval_us(us, timing["ramp_ms"]*1000)
        return Preset(f"BOTH ELBOW {count} {'Q' if quintic else 'T'} {us} CLEAR", 3,
                      (required-300)/1000, curve, us, required, True, axis=2, count=count,
                      first_us=first, last_us=first)

    axis = p["axis"]
    fast_j1 = holding and axis == 1 and count == 155
    if quintic:
        if not fast_j1 or period not in QUINTIC_PERIODS:
            raise ValueError("单轴五次仅支持双轴保持下的 J1、155 步、10 / 6 / 4 ms。")
        token = "QUINT"
        first = last = {10: 96750, 6: 58000, 4: 38750}[period]
    else:
        if not (period == 12 or (axis == 2 and period == 8) or (fast_j1 and curve == "ramp")):
            raise ValueError("普通 J1 仅限 12 ms，J2 可用 12 或 8 ms，J1 提速需双轴保持及 155 步梯形。")
        token = curve.upper()
        first = last = us
        if curve == "ramp":
            first = first_interval_us(us)
            last = first_interval_us(us, 500000) if period == 4 else first
    command = f"{token} {axis} {p['direction']} {count} {period}"
    required = required_hold_ms(quintic, period)
    return Preset(("BOTH " if holding else "") + command, 3 if holding else 1 << (axis-1),
                  (required-300)/1000, curve, us, required if holding else 0,
                  axis=axis, count=count, first_us=first, last_us=last)
