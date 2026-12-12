"""单圈绝对编码器验收。码误差限为半格，回绕必须发生且复位恢复初始读数。"""
import json
from math import pi, tau
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from studio.control import Session
from studio.instruments import instrument_config
from studio.project import Project


def verify_r2():
    with Session.load(ROOT/"examples/Arm500_R2") as arm:
        initial = arm.sensors()
        assert len(initial) == 12
        assert initial["J1_MT6701"]["raw_count"] == 1365
        assert initial["J2_MT6701"]["raw_count"] == 4324
        # 位置伺服经真实步进将 J1 驱过 0，再反向回到正侧。不直接写入关节状态。
        arm.schedule([(1.2,{"J1":-.11}), (2.4,{"J1":.09})])
        previous = initial["J1_MT6701"]
        wraps = []
        max_err = 0.
        for _ in range(round(2.6/arm.dt)):
            arm.step()
            sensors = arm.sensors()
            current = sensors["J1_MT6701"]
            if current["time"] == previous["time"]:
                continue
            raw = current["raw_count"]
            assert type(raw) is int and 0 <= raw < 16384
            delta = current["value"] - sensors["J1_position"]["value"]
            max_err = max(max_err, abs((delta+pi)%tau-pi))
            assert abs(raw*tau/16384-current["value"]) < 1e-12
            if abs(raw-previous["raw_count"]) > 8192:
                wraps.append((previous["raw_count"], raw, current["time"]))
            previous = current
        assert max_err <= .5*tau/16384 + 1e-12
        assert len(wraps)==2 and wraps[0][0]<wraps[0][1] and wraps[1][0]>wraps[1][1], wraps
        arm.reset()
        assert arm.sensors() == initial
        return dict(initial_counts=[1365,4324], J1_wraps=wraps, max_sample_error_rad=max_err,
                    reset_matches=True, conventional_sensor_count=len(initial)-2)


def verify_bins_and_direction():
    p = Project.open(ROOT/"examples/bench")
    # 两位编码器：四个码的中心依次是 0°, 90°, 180°, 270°。
    configs = []
    half = pi/4
    cases = [("before",half-1e-8,0), ("midpoint",half,1), ("after",half+1e-8,1),
             ("last_to_zero",7*half,0), ("negative_before",-half-1e-8,3),
             ("negative_midpoint",-half,0), ("full_turn",tau,0), ("multi_turn",2*tau+pi/2,1)]
    for name,bias,_ in cases:
        configs.append(dict(name=name,joint="shoulder",kind="position",bits=2,bias=bias))
    configs.append(dict(name="reversed",joint="shoulder",bits=4,direction=-1,rate_hz=100))
    p.data["sensors"] = configs
    with Session(p) as arm:
        readings = arm.sensors()
        bins = {name:readings[name]["raw_count"] for name,_,_ in cases}
        assert bins == {name:result for name,_,result in cases}, bins
        arm.set_target("shoulder", .40)
        arm.wait(.9)
        reading = arm.sensors()["reversed"]
        assert reading["raw_count"] == 15, reading
    return dict(two_bit_counts=bins, reverse_direction_count=reading["raw_count"])


def verify_bad_configs():
    p = Project.open(ROOT/"examples/Arm500_R2")
    for extra in (dict(bits=14,joint="jaw"),dict(bits=14,kind="velocity"),
                  dict(bits=True),dict(bits=2.5),dict(bits=25),dict(bits=0),
                  dict(bits=14,direction=0),dict(direction=-1),dict(bits=14,resolution=.1)):
        p.data["sensors"] = [dict(name="bad",joint="J1",kind="position") | extra]
        try:
            instrument_config(p)
        except ValueError as exc:
            assert "bad" in str(exc)
        else:
            raise AssertionError(extra)


if __name__ == "__main__":
    report = dict(r2=verify_r2(),boundaries=verify_bins_and_direction())
    verify_bad_configs()
    output = json.dumps(report,indent=2)
    (ROOT/"evidence/absolute-encoder.json").write_text(output+"\n",encoding="utf-8")
    print(output)
