"""回归验证偏置关节轴、旋转基座、非零参考位和 R2 夹爪联动。"""
import json
from math import dist
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from studio.control import Session
from studio.simulation import Engine
from studio.planning import plan_position
from p0 import save_png

ROBOT = """<mujoco><compiler angle="radian"/>
<worldbody><body name="arm" pos=".012 .02 .03" euler=".2 -.3 .02">
  <joint name="yaw" type="hinge" axis=".1 .2 1" pos=".02 .03 0" ref=".1" range="-1 1" damping=".2"/>
  <geom type="capsule" fromto="0 0 0 .1 0 0" size=".01"/>
  <body name="slider" pos=".1 0 0">
    <joint name="slide" type="slide" axis="1 0 0" range="0 .2" damping="2"/>
    <geom type="sphere" size=".01"/><site name="tip" pos=".04 0 0" euler=".2 .1 -.5"/>
  </body></body></worldbody>
<actuator><position joint="yaw" kp="8" kv=".1"/><position joint="slide" kp="200" kv="5"/></actuator></mujoco>"""


def verify_offset(directory):
    (directory / "offset.xml").write_text(ROBOT, encoding="utf-8")
    spec = SimpleNamespace(root=directory, data=dict(robot="offset.xml", tip="tip", timestep=.002,
                           base=dict(pos=[.03,.01,.1], euler=[.13,.21,-.7]), scene=[]))
    engine = Engine(spec)
    try:
        target = engine.forward(dict(yaw=.45, slide=.04))["pos"]
        plan = plan_position(engine, target)
        assert plan["ok"]
        for key, value in plan["targets"].items():
            engine.set_target(key, value)
        max_pos, max_quat = 0, 0
        for _ in range(800):
            engine.step()
            fk, actual = engine.forward(), engine.state()["tip"]
            max_pos = max(max_pos, dist(fk["pos"], actual["pos"]))
            # 四元数 q 与 -q 表示同一姿态。
            q1, q2 = np.array(fk["quat"]), np.array(actual["quat"])
            max_quat = max(max_quat, min(np.linalg.norm(q1-q2), np.linalg.norm(q1+q2)))
        assert max_pos < .0001 and max_quat < 1e-7
        return dict(offset_axis_max_fk_error_m=max_pos, quaternion_max_difference=max_quat,
                    offset_ik_residual_m=plan["error_m"])
    finally:
        engine.close()


def verify_r2():
    with Session.load(ROOT / "examples/Arm500_R2") as arm:
        def render(mode):
            return arm.engine.render(960,640,315,-31,1.14,[.04,.065,.06],collision=mode)
        view = render(False).copy()
        proxies = render(True).copy()
        assert view.shape == proxies.shape and np.any(view != proxies)
        for name, pixels in [("r2-visual", view), ("r2-collision", proxies)]:
            save_png(ROOT / "evidence" / (name + ".png"), pixels)
        jaw = arm.joints()["jaw"]
        arm.set_target("jaw", jaw["minimum"])
        arm.wait(.7)
        joints = arm.joints()
        assert joints["jaw_follower"]["target"] is None
        difference = abs(joints["jaw_follower"]["value"] - joints["jaw"]["value"])
        assert difference < .001
        try:
            arm.set_target("jaw_follower", .001)
        except ValueError:
            pass
        else:
            raise AssertionError("不应允许独立命令从动夹指")
        return dict(linkage_error_m=difference,
                    jaw_travel_m=jaw["value"] - joints["jaw"]["value"],
                    fk_error_m=dist(arm.engine.forward()["pos"], arm.pose()["pos"]))


if __name__ == "__main__":
    with TemporaryDirectory() as temp:
        out = dict(offset_axis=verify_offset(Path(temp)), arm500_r2=verify_r2())
    report = json.dumps(out, indent=2)
    (ROOT/"evidence/backend.json").write_text(report+"\n", encoding="utf-8")
    print(report)
