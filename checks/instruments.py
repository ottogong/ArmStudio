"""相机/传感器验收。独立判据：投影 ≤1.25 px，板面深度 ≤0.2 mm，
姿态矩阵 ≤1e-7，采样值 ≤1e-10 SI。所有采集均来自真实渲染和物理步进。"""
from copy import deepcopy
import json
from math import cos, dist, radians, sin
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from studio.control import Session
from studio.project import Project
from studio.instruments import instrument_config
from p0 import save_png


def rz(angle):
    c, s = cos(angle), sin(angle)
    return np.array([[c,-s,0.],[s,c,0.],[0.,0.,1.]])


def verify_marker(frame, marker):
    """用图像轮廓检验投影，用内侧像素对应的已知水平板面检验 Z 深度。"""
    K, T = np.array(frame["K"]), np.array(frame["T_camera_world"])
    xyz = np.array(marker["pos"])
    xyz[2] += marker["size"][2] / 2.
    camera_xyz = T[:3,:3] @ xyz + T[:3,3]
    predicted = (K @ camera_xyz)[:2] / camera_xyz[2]
    bgr = frame["bgr"]
    assert bgr.dtype == np.uint8 and bgr.flags.c_contiguous
    z = frame["depth"]
    assert z.dtype == np.float32 and z.shape == bgr.shape[:2]
    # 板子很薄，水平顶面与全色轮廓的像素中心之差应小于一个像素。
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, (140,65,40), (160,255,255))
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    assert contours, "图像中未找到品红色小板"
    contour = max(contours, key=cv2.contourArea)
    moments = cv2.moments(contour)
    measured = [moments["m10"]/moments["m00"], moments["m01"]/moments["m00"]]
    reproj = dist(predicted, measured)
    assert reproj <= 1.25, (reproj, predicted, measured)
    u, v = np.rint(measured).astype(int)
    to_world = np.array(frame["T_world_camera"])
    ray = to_world[:3,:3] @ np.linalg.solve(K, [u,v,1.])
    expected_z = (xyz[2] - to_world[2,3]) / ray[2]
    depth_error = abs(float(z[v,u]) - expected_z)
    assert depth_error < .0002, (z[v,u], expected_z)
    return dict(time=frame["time"], pixel=measured, projection_error_px=reproj,
                depth_m=float(z[v,u]), depth_error_m=float(depth_error))


def run(root):
    original = ROOT / "examples/bench"
    shutil.copytree(original, root)
    p = Project.open(root)
    default_cams, _ = instrument_config(p)
    mount = dict(name="link_cam", mount="forearm", pos=[-.025,-.03,.30],
                 quat=[cos(radians(4)),sin(radians(4)),0.,0.],
                 fovy_deg=66., width=512, height=384)
    p.data["cameras"] = [*default_cams, mount]
    p.data["sensors"] = [dict(name="encoder", joint="shoulder", kind="position",
                              bias=.07, resolution=.01, rate_hz=37),
                         dict(name="tach", joint="elbow", kind="velocity", rate_hz=500)]
    marker = dict(name="marker", kind="obstacle", pos=[-.024,-.076,.0015], size=[.018,.018,.0006],
                  euler=[0,0,0], mass=.01, friction=.5, rgba=[1,0,1,1])
    p.data["scene"].append(marker)
    p.save()
    with Session.load(root) as s:
        engine = s.engine
        names = engine.cameras()
        assert set(names) == {"overhead","link_cam"}
        first, restoring = engine.capture("overhead", True), engine.sensors()
        assert np.isnan(first["depth"][0,0])
        checks = [verify_marker(first,marker)]
        # 长期保存的 frame 不得被下一帧覆盖。切换尺寸及主视图不应改动采集相机。
        snapshot = first["bgr"].copy()
        second = engine.capture("link_cam", True)
        checks.append(verify_marker(second,marker))
        before_T = np.array(second["T_world_camera"])
        s.set_target("shoulder", -.38)
        s.set_target("elbow", -.16)
        stamps = []
        previous = None
        for i in range(1,126):
            s.step()
            readings = engine.sensors()
            enc = readings["encoder"]
            speed = readings["tach"]
            assert abs(speed["value"] - engine.data.joint("elbow").qvel[0]) < 1e-10
            if not previous or previous["time"] != enc["time"]:
                stamps.append(enc["time"])
                ideal = .07 + s.joints()["shoulder"]["value"]
                assert abs(enc["value"] - round(ideal/.01)*.01) < 1e-10
            else:
                assert enc == previous
            previous = enc
        expected_stamps = [0.] + [np.ceil(k / (37*s.dt) - 1e-12)*s.dt for k in range(1,10)]
        assert np.allclose(stamps, expected_stamps, rtol=0, atol=1e-12), stamps
        assert speed["unit"] == "rad/s" and enc["unit"] == "rad"
        q = s.joints()
        a, b = q["shoulder"]["value"], q["elbow"]["value"]
        body_r = rz(a+b)
        expected_pos = np.array([.09*cos(a),.09*sin(a),.068]) + body_r @ mount["pos"]
        engine.render(384,240,120,-30,.65,[0.,0.,.05])
        moving = engine.capture("link_cam", True)
        checks.append(verify_marker(moving, marker))
        after_T = np.array(moving["T_world_camera"])
        pos_err = dist(after_T[:3,3], expected_pos)
        rot_err = np.max(np.abs(after_T[:3,:3] - body_r @ before_T[:3,:3]))
        assert pos_err < 1e-7 and rot_err < 1e-7
        assert not np.array_equal(second["bgr"], moving["bgr"])
        third = engine.capture("overhead")
        assert np.array_equal(first["T_world_camera"], third["T_world_camera"]) and third["depth"] is None
        assert np.array_equal(first["bgr"],snapshot)
        for name,frame in [("instruments-fixed",first),("instruments-mounted",moving)]:
            save_png(ROOT / "evidence" / (name + ".png"), cv2.cvtColor(frame["bgr"],cv2.COLOR_BGR2RGB))
        s.reset()
        reset = engine.capture("overhead", True)
        assert reset["time"] == 0 and engine.sensors() == restoring
        assert np.array_equal(reset["bgr"], first["bgr"])
        assert np.array_equal(reset["depth"], first["depth"], equal_nan=True)
    # 明确挂载失效与恢复，原项目清单不变。
    invalid = deepcopy(p)
    invalid.data["cameras"][1]["mount"] = "removed_link"
    try:
        instrument_config(invalid)
    except ValueError as exc:
        assert "removed_link" in str(exc) and "link_cam" in str(exc)
    else:
        raise AssertionError("接受了无效的相机挂载")
    invalid.data.pop("cameras")
    invalid.data["sensors"][0]["joint"] = "removed_axis"
    try:
        instrument_config(invalid)
    except ValueError as exc:
        assert "removed_axis" in str(exc) and "encoder" in str(exc)
    else:
        raise AssertionError("接受了失效的关节绑定")
    with Session.load(ROOT / "examples/Arm500_R2") as s:
        s.set_target("jaw", .003)
        s.wait(.2)
        jaw = s.engine.sensors()["jaw_position"]
        vel = s.engine.sensors()["jaw_velocity"]
        assert jaw["unit"] == "m" and vel["unit"] == "m/s"
        assert abs(jaw["value"] - s.joints()["jaw"]["value"]) < 1e-10
    return dict(image_checks=checks, mount_translation_error_m=pos_err, mount_rotation_error=rot_err,
                encoder_stamps_s=stamps, reset_color_and_depth_identical=True,
                linear_encoder=jaw, invalid_mount_and_joint_rejected=True)


if __name__ == "__main__":
    with TemporaryDirectory() as folder:
        report = run(Path(folder)/"project")
    output = json.dumps(report, indent=2, ensure_ascii=False)
    (ROOT/"evidence/instruments.json").write_text(output+"\n", encoding="utf-8")
    print(output)
