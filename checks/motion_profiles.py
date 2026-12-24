"""V3.2.1 纯计算回归。只使用可公开的轨迹摘要，无硬件、Qt 或外部工程依赖。"""
from copy import deepcopy
from hashlib import sha256
from math import isclose
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from studio.hardware.curves import observation_series, preview_axis
from studio.hardware.curve_xh09 import PRESETS, Preset, preview_preset
from studio.hardware.profiles import default_profile, load_profile, pulses_per_turn, save_profile, validate_profile
from studio.hardware.xh09_presets import prepare_preset


def reject(fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except ValueError:
        return
    raise AssertionError(f"应拒绝 {fn.__name__}: {args}, {kwargs}")


def profiles():
    p = default_profile("xh09", ["J1", "J2"])
    assert pulses_per_turn(p["joints"]["J1"]["hardware"]) == 11200
    p["joints"]["J1"]["measured"]["average_deg_s"] = 6.7
    with TemporaryDirectory() as tmp:
        path = Path(tmp)/"配置.json"
        save_profile(path, p)
        assert load_profile(path, "xh09", ("J1", "J2")) == p
        reject(load_profile, path, "mock")
        reject(load_profile, path, "xh09", ("J2", "J3"))
        for value in (True, 1.5, -1, 0, float("inf"), float("nan"), "16"):
            bad = deepcopy(p)
            bad["joints"]["J1"]["hardware"]["microsteps"] = value
            reject(save_profile, path, bad)
            assert load_profile(path) == p
        path.write_text('{"schema":"x","schema":"y"}', encoding="utf-8")
        reject(load_profile, path)
    for key, value in (("threshold_deg", float("nan")), ("short_ms", 0), ("long_curve", "unknown"),
                       ("accel_ms", -1), ("search_deg_s", True), ("unrecognized", 1)):
        bad = deepcopy(p)
        bad["joints"]["J2"]["planning"][key] = value
        reject(validate_profile, bad)
    for name, delta, leg, n in (("J1", 90, 13.125, 2800), ("J2", -45, 3.28125, 1400)):
        tr = preview_axis(p, name, delta)
        assert tr.total_s == leg and len(tr.edges_s[0]) == n
        assert np.isclose(tr.angle[-1, 0], delta) and np.isclose(tr.pulse_angle[-1, 0], delta)
        assert np.isclose(np.max(abs(tr.speed)), tr.peak_deg_s)
        assert np.isclose(tr.motor_rpm, tr.peak_deg_s*3.5/6)
        assert np.isclose(tr.average_deg_s, abs(delta)/leg)
        assert np.isclose(tr.search_s, leg)
        assert np.allclose(tr.acceleration[[0, -1]], 0)
        assert np.isclose(tr.jerk[0, 0], 60*delta/leg**3)
        assert np.all(np.diff(tr.edges_s[0]) > 0)
    assert preview_axis(p, "J1", 19.999).curve == "trapezoid"
    assert preview_axis(p, "J1", -20).curve == "quintic"
    short = preview_axis(p, "J1", .04)
    assert short.accel_s < .2 and len(short.edges_s[0]) == 1 and not short.series("interval")
    p["joints"]["J1"]["planning"]["decel_ms"] = 500.
    ramp = preview_axis(p, "J1", 155*360/11200)
    assert isclose(ramp.total_s, 1.9) and isclose(ramp.decel_s, .5)
    for v in (True, float("nan"), float("inf"), 0, .0001, 36000):
        reject(preview_axis, p, "J1", v)
    generic = default_profile("sample", ["waist", "wrist", "tool"])
    generic["joints"]["tool"]["hardware"].update(ratio=5., microsteps=4)
    assert preview_axis(generic, "tool", 9.).names == ("tool",)
    assert len(preview_axis(generic, "tool", 9.).edges_s[0]) == 100


def check_single(p, tr):
    # 对照适配器的独立动作与回执约束。
    c = "ramp" if p.curve == "trapezoid" else p.curve
    fields = {
        "leg": dict(direction="A", curve=c, period_ms=p.period_ms),
        "elbow": dict(count=p.size, curve=c, period_ms=p.period_ms),
        "jog": dict(axis=p.axis, direction="A", count=p.size, curve=c, period_ms=p.period_ms, both=True),
        "sweep": dict(degrees=15 if p.size == 467 else 90),
    }
    params = dict(confirmed=True, **fields[p.mode])
    action = "test_joint" if p.mode == "jog" else "test_"+p.mode
    spec = prepare_preset(action, params, p.mode != "sweep")
    first_leg = tr.edges_s[0][:p.size]
    intervals = np.rint(np.diff(first_leg)*1e6).astype(np.int64)
    assert min(intervals) == spec.minimum_us
    assert intervals[0] == spec.first_us and intervals[-1] == spec.last_us
    assert len(tr.edges_s[0]) == p.size*(1 if p.mode == "leg" else 2)
    if p.mode == "leg":
        back = preview_preset(p, direction="B")
        assert np.allclose([back.pulse_angle[0, 0], back.pulse_angle[-1, 0]], [90., 0.])
    else:
        assert np.isclose(tr.pulse_angle[-1, 0], tr.pulse_angle[0, 0])
    if p.mode == "jog" and p.period_ms == 4 and p.curve == "trapezoid":
        assert (intervals[0], intervals[-1]) == (20750, 32750) and tr.leg_s == .97


def presets():
    # 摘要由 2026-12-24 D2V15 原始 quintic_table.edges、circle_table.plan、line_geometry.plan_line
    # 逐项生成。采用当前 PRESETS 顺序，int32 小端，单轴存单程 250 μs 刻度，联动存有符号脉冲位置。
    expected = {
        "quintic": "e0bdd33c82666cac26d45cd4ae1904815720fc0341c77f86c0a92087b48f8cef",
        "line": "38fdcf3a2fd301feb058a5a31a5b267ba6552f43e8b6214c1e56a3b8cceeabfe",
        "circle": "4f0add4dcfbd825f1e862a5448494766d7f0407ecf55f48cb1a74d124ebc3440",
    }
    hashes = {key: sha256() for key in expected}
    assert len(set(PRESETS)) == len(PRESETS) == 68
    for p in PRESETS:
        tr = preview_preset(p)
        for metric in ("angle", "speed", "acceleration", "jerk", "pulse", "interval", "xy"):
            for s in tr.series(metric).values():
                assert len(s.x) == len(s.y) and np.all(np.isfinite(s.y))
        if p.axis:
            check_single(p, tr)
            if p.curve == "quintic":
                ticks = np.rint((tr.edges_s[0][:p.size]-.4)*4000).astype("<i4")
                hashes["quintic"].update(ticks.tobytes())
        elif p.mode == "circle":
            pulses = np.rint((tr.pulse_angle[2:-1]-[0, 90])*(11200/360)).astype("<i4")
            hashes["circle"].update(pulses.tobytes())
            assert np.allclose(tr.xy[0], tr.xy[-1])
        else:
            err = 0.
            for angle in range(360):
                line = preview_preset(p, angle=angle)
                pulses = np.rint((line.pulse_angle[1:-1]-[0, 90])*(11200/360)).astype("<i4")
                hashes["line"].update(pulses.tobytes())
                assert np.array_equal(pulses, pulses[::-1])
                assert np.isclose(line.total_s, 4.05 if p.size == 10 else 6.65)
                assert np.isclose(line.leg_s, 1.2 if p.size == 10 else 2.5)
                err = max(err, np.linalg.norm(line.xy-line.pulse_xy, axis=1).max())
            assert err <= (.16669 if p.size == 10 else .17437)
    assert {key: h.hexdigest() for key, h in hashes.items()} == expected
    reject(preview_preset, Preset("leg", "quintic", 2800, 1, 1.25))
    reject(preview_preset, Preset("line", "quintic", 12))
    for angle in (True, 1.5, 360, -1):
        reject(preview_preset, PRESETS[0], angle=angle)


def records():
    def row(t, angle, cid="c", mock=False):
        return dict(event="sample", host_s=t, is_mock=mock, device_id="unit", connection_id=cid,
                    commanded_deg={"tool": 15.}, measured_deg={} if angle is None else {"tool": angle})
    samples = [row(3., 1.), row(4., 2.), row(5., None), row(6., 3.), row(6.5, 3.1)]
    s = observation_series(samples, "unit", "tool")["measured"]
    assert np.allclose(s.x, [0., .5]) and np.allclose(s.y, [3., 3.1])
    duplicate = observation_series(samples+[row(6.5, 3.2)], "unit", "tool")["measured"]
    assert np.allclose(duplicate.x, [0., .5, .5]) and np.allclose(duplicate.y, [3., 3.1, 3.2])
    assert not observation_series(samples+[row(7., None, "new")], "unit", "tool")
    simulated = observation_series([row(1., 13., mock=True)], "unit", "tool")
    assert list(simulated) == ["mock"]


if __name__ == "__main__":
    profiles()
    presets()
    records()
    assert "PySide6" not in sys.modules and "serial" not in sys.modules
    print("PASS profiles, 68 D2V15 variants, 720 directions, pulse tables and feedback source isolation")
