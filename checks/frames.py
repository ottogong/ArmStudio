"""在旋转臂及转台安装的双滑台上核对坐标轴、原始像素深度及独立脚本 RPC。"""
import argparse
from copy import deepcopy
import json
import math
from pathlib import Path
import pickle
import subprocess
import sys
from tempfile import TemporaryDirectory
import xml.etree.ElementTree as ET

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from studio.control import Session
from studio.instruments import instrument_config
from studio.project import Project


def close(actual, expected, tol=1.e-10):
    np.testing.assert_allclose(actual, expected, rtol=0, atol=tol)


def rejects(call, fragment):
    try:
        call()
    except ValueError as exc:
        assert fragment in str(exc), str(exc)
    else:
        raise AssertionError(fragment)


def top_depth(snap, frame):
    # 三个不共线顶面点有已知物体局部坐标。用独立的渲染深度和 BGR 核对变换。
    local = [[-.011, -.007, .025], [.012, -.004, .025], [.006, .011, .025]]
    xyz = np.array(snap.transform_point(local, "object:cube", "camera:overhead"))
    projected = xyz @ np.array(frame["K"]).T
    pixels = np.rint(projected[:, :2] / projected[:, 2:]).astype(int)
    normal = np.array(snap.transform_direction([0, 0, 1], "object:cube", "camera:overhead"))
    errors = []
    for u, v in pixels:
        ray = np.linalg.solve(frame["K"], [u, v, 1.])
        expected = float(normal @ xyz[0]) / (normal @ ray)
        depth = float(frame["depth"][v, u])
        b, g, r = (int(c) for c in frame["bgr"][v, u])
        assert r > g + 15 and g > b + 10, (u, v, b, g, r)
        errors.append(abs(depth - expected))
    assert max(errors) < .0005, errors
    return {"pixels_uv": pixels.tolist(), "max_depth_error_mm": 1000 * max(errors)}


def rotary(tmp):
    project = Project.open(ROOT/"examples/Arm500_R2").save_as(tmp/"R2")
    default = instrument_config(project)[0]
    project.data["cameras"] = [*default, dict(name="hand", mount="wrist", pos=[.018, -.008, .07],
        quat=[math.sqrt(.5), 0., 0., math.sqrt(.5)], width=128, height=96, fovy_deg=55)]
    cube = next(obj for obj in project.data["scene"] if obj["name"] == "cube")
    cube.update(pos=[-.19, .27, .085], euler=[.22, -.16, .31])
    project.save()
    with Session(project) as arm:
        before = arm.frames()
        assert {"body:right", "body:left", "site:tip", "camera:hand", "object:goal"} <= set(before)
        assert all("__studio_mount" not in n and "__scene_" not in n for n in before)
        results = []
        for moving in (False, True):
            if moving:
                arm.set_target("J1", arm.joints()["J1"]["value"] + .32)
                arm.set_target("jaw", 0.)
                arm.wait(.7)
            group = arm.capture_set(["overhead", "hand"], depth=True, frames=list(before))
            snap = group["poses"]
            assert snap.time == arm.clock == group["time"]
            close(snap.pose("site:tip")["pos"], group["tip"]["pos"])
            close(snap.pose("site:tip", "body:wrist")["pos"], [0, 0, -.084])
            close(snap.pose("camera:hand", "body:wrist")["pos"], [.018, -.008, .07])
            close(snap.pose("object:cube")["pos"], group["objects"]["cube"])
            for name, frame in group["frames"].items():
                assert frame["time"] == snap.time
                close(snap.pose("camera:" + name)["T"], frame["T_world_camera"])
                close(snap.pose("world", "camera:" + name)["T"], frame["T_camera_world"])
            results.append(top_depth(snap, group["frames"]["overhead"]))
        hand_motion = math.dist(before.pose("camera:hand")["pos"], snap.pose("camera:hand")["pos"])
        drop = before.pose("object:cube")["pos"][2] - snap.pose("object:cube")["pos"][2]
        cube_rotation = abs(np.dot(before.pose("object:cube")["quat"], snap.pose("object:cube")["quat"]))
        assert hand_motion > .035 and drop > .055 and cube_rotation < .999, (hand_motion, drop, cube_rotation)
        close(before.pose("camera:hand", "body:wrist")["T"], snap.pose("camera:hand", "body:wrist")["T"])
        arm.reset()
        assert arm.clock == 0 and snap.time > .69 and before.time == 0
    close(pickle.loads(pickle.dumps(snap)).pose("object:cube")["T"], snap.pose("object:cube")["T"])
    return dict(names=list(before), stamps_s=[before.time, snap.time], hand_travel_m=hand_motion,
                cube_drop_m=drop, cube_rotation_rad=2 * math.acos(min(1., cube_rotation)),
                optical_checks=results)


def prismatic(tmp):
    project = Project.open(ROOT/"examples/xy_obstacle").save_as(tmp/"双滑台")
    xml = project.root/project.data["robot"]
    tree = ET.parse(xml)
    ET.SubElement(tree.find(".//body[@name='tool_y']"), "body", name="tip", pos=".01 .02 .03")
    tree.write(xml, encoding="utf-8")
    angle = .47
    project.data["base"] = dict(pos=[.12, -.04, .08], euler=[0, 0, angle])
    target = deepcopy(next(obj for obj in project.data["scene"] if obj["kind"] == "table"))
    target.update(name="tip", kind="target", size=[.01] * 3)
    project.data["scene"].append(target)
    project.data["cameras"] = [dict(name="tip", mount="tool_y", pos=[0, 0, .05])]
    project.save()
    R = np.array([[math.cos(angle), -math.sin(angle), 0],
                  [math.sin(angle), math.cos(angle), 0], [0, 0, 1]])
    with Session(project) as arm:
        old = arm.frames()
        assert {"body:tip", "site:tip", "object:tip", "camera:tip"} <= set(old)
        rejects(lambda: arm.frames("tip"), "body:tip")
        rejects(lambda: old.pose("tip"), "site:tip")
        rejects(lambda: arm.frames({"world"}), "names")
        rejects(lambda: arm.frames(["no:such"]), "no:such")
        assert arm.frames([]).names == ("world",)
        assert arm.frames(["site:tip", "world", "site:tip"]).names == ("world", "site:tip")
        arm.set_target("x", .065)
        arm.set_target("y", .038)
        arm.wait(.38)
        snap = arm.frames()
        q = arm.joints()
        expected = [.12, -.04, .08] + R @ [q["x"]["value"] - .075, q["y"]["value"], .032]
        close(snap.pose("site:tip")["pos"], expected)
        close(snap.pose("site:tip")["quat"], [math.cos(angle/2), 0, 0, math.sin(angle/2)])
        close(snap.pose("body:tip", "site:tip")["pos"], [.01, .02, .03])
        close(snap.transform_direction([2, 3, -4], "camera:tip", "body:tool_y"), [2, -3, 4])
        vectors = np.array([[.01, .12, -.21], [-.2, .001, .005]])
        for f in (snap.transform_point, snap.transform_direction):
            close(f(f(vectors, "camera:tip", "object:tip"), "object:tip", "camera:tip"), vectors)
            assert f([], "world") == []
            for bad in ([1, 2], [[1], [2, 3, 4]], [1, 0, math.nan], [1, 2, 3j]):
                rejects(lambda: f(bad, "world"), "有限实数")
        pose_result = snap.pose("site:tip")
        pose_result["T"][0][0] = .123
        close(snap.pose("site:tip")["T"][0][0], R[0, 0])
        travel = math.dist(old.pose("site:tip")["pos"], expected)
        assert travel > .065
    # 走与桌面 F5 相同的 ScriptRunner、spawn、命令时钟和 Pipe 往返。
    script = project.root/"scripts/frames_rpc.py"
    script.write_text(
        'snap = arm.frames("site:tip")\n'
        'arm.set_target("x", .04)\narm.wait(.20)\n'
        'group = arm.capture_set(["tip"], frames=["site:tip", "camera:tip"])\n'
        'new = group["poses"]\n'
        'assert new.time == group["time"] > snap.time\n'
        'assert new.pose("site:tip")["pos"] != snap.pose("site:tip")["pos"]\n'
        'assert abs(new.transform_point([0,0,0], "site:tip", "camera:tip")[2] - .05) < 1e-8\n'
        'print("FRAMES_RPC_OK")\n', encoding="utf-8")
    proc = subprocess.run([sys.executable, str(ROOT/"main.py"), str(project.root/"project.json"),
                           "--script", "scripts/frames_rpc.py", "--record"], capture_output=True, timeout=45)
    assert proc.returncode == 0 and b"FRAMES_RPC_OK" in proc.stdout, (proc.stdout[-2500:], proc.stderr[-2500:])
    return dict(same_local_name=[n for n in snap if n.endswith(":tip")], rotated_base_rad=angle,
                travel_m=travel, time_s=snap.time, analytic_pose_error_m=math.dist(expected, snap.pose("site:tip")["pos"]),
                spawn_marker="FRAMES_RPC_OK")


def qt_f5(tmp):
    from PySide6 import QtCore as C, QtWidgets as W
    from PySide6.QtTest import QTest
    from desktop import await_condition
    from studio.editor_api import candidates, context, example
    from studio.ui import MainWindow

    app = W.QApplication.instance() or W.QApplication([])
    project = Project.open(tmp/"双滑台")
    win = MainWindow(project)
    try:
        win.show()
        ed = win.show_tool("editor")
        script = project.root/"scripts/frames_rpc.py"
        ed.open_path(script)
        tip = candidates(context('arm.frames("body:ti'), win.session)
        assert [item[0] for item in tip] == ["body:tip"]
        sample = example("frames", win.session)
        ed.code.setPlainText(sample + "\n" + script.read_text(encoding="utf-8"))
        ed.raise_()
        ed.activateWindow()
        ed.code.setFocus()
        QTest.qWait(60)
        QTest.keyClick(ed.code, C.Qt.Key.Key_F5)
        await_condition(lambda: "FRAMES_RPC_OK" in ed.output.toPlainText(), "F5 坐标示例未输出成功标记", 30)
        await_condition(lambda: not win.runner.active, "F5 坐标示例未结束", 5)
        assert win.runner.last_result == "脚本完成"
        return dict(platform=app.platformName(), completed=win.runner.last_result, completion=tip[0][0])
    finally:
        win.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--desktop", action="store_true", help="额外运行实际 Qt 编辑器的 F5 和 API 示例")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="ArmStudio 坐标系 ") as folder:
        result = dict(r2=rotary(Path(folder)), xy=prismatic(Path(folder)))
        if args.desktop:
            result["desktop"] = qt_f5(Path(folder))
    report = json.dumps(result, ensure_ascii=False, indent=2)
    if args.report:
        args.report.write_text(report + "\n", encoding="utf-8")
    print(report)
