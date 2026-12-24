"""D2V15 and compatible simulated benches. Never imports serial or Qt."""
from .descriptions import base_fields, choices
from .xh09_presets import ELBOW_QUINTIC, QUINTIC_PERIODS

UNITS = dict(period_ms="ms", count="pulses", distance="mm", radius="mm", angle="deg", degrees="deg")
COMBINATIONS = {
    "test_joint": [
        dict(period_ms=[12], curve=["flat", "ramp"]),
        dict(axis=[2], period_ms=[8], curve=["flat", "ramp"]),
        dict(axis=[1], count=[155], period_ms=[10, 8, 6, 4], curve=["ramp"], both=[True]),
        dict(axis=[1], count=[155], period_ms=list(QUINTIC_PERIODS), curve=["quintic"], both=[True]),
    ],
    "test_leg": [dict(curve=["quintic"]), dict(curve=["ramp"], period_ms=[4])],
    "test_elbow": [dict(count=[n], period_ms=list(table)) for n, table in ELBOW_QUINTIC.items()],
    "test_circle": [dict(radius=[5, 8]), dict(radius=[100], curve=["quintic"])],
}


def describe(caps, presets, bench=True):
    modes = {"hold": dict(fields={}, confirmation=[dict(prompt="confirm_hold", field="confirmed")])}
    for action, fields in presets.items():
        prompt = "confirm_joint" if action in ("test_joint", "test_jog") else "confirm_pose"
        rules = [dict(prompt=prompt, field="confirmed")]
        if action == "test_leg":
            rules = [dict(prompt=p, field="confirmed", when=dict(direction=d))
                     for d, p in (("A", "confirm_pose"), ("B", "confirm_back"))]
        if action == "test_circle":
            rules.append(dict(prompt="large", when=dict(radius=100), field="large_confirmed"))
        modes[action] = dict(fields={k: choices(v, UNITS.get(k, "")) for k, v in fields.items()},
                             combinations=COMBINATIONS.get(action, [{}]), confirmation=rules,
                             hold={"test_leg": "fresh", "test_elbow": "fresh", "test_line": "fresh",
                                   "test_joint": "both", "test_jog": "optional"}.get(action, "released"))
    return base_fields(caps, unit="deg", kind="hinge",
                       sensors=["synthetic_position"] if caps["is_mock"] else ["step_counter"],
                       preview=["axis", "presets", "xy"] if bench else ["axis"],
                       modes=modes, state_fields={"phase": "", "reason": "", "remaining_ms": "ms"},
                       limits="limits" if bench else "jog_limits")
