"""实际手柄窗口与独立 MuJoCo 会话对照世界坐标点动。"""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import sleep
import xml.etree.ElementTree as ET

import numpy as np
from PySide6 import QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
from studio.control import Session
from studio.gamepad import Jog, PadState
from studio.gamepad_exchange import Publisher
from studio.gamepad_world import WorldMapping
from studio.project import Project
from studio.scripting import execute_script
from studio.teach import export_teach, teach_segments
from studio.ui import MainWindow


def xyz_fixture(root):
    project = Project.open(APP / "examples/xy_obstacle").save_as(root / "三轴验证台")
    path = project.root / project.data["robot"]
    robot = ET.parse(path)
    carriage = robot.find(".//body[@name='tool_y']")
    z = ET.SubElement(carriage, "body", name="tool_z", gravcomp="1")
    ET.SubElement(z, "joint", name="lift", type="slide", axis="0 0 1", range="-.025 .025", damping="4")
    ET.SubElement(z, "inertial", pos="0 0 0", mass=".04", diaginertia=".00002 .00002 .00002")
    site = carriage.find("site[@name='tip']")
    carriage.remove(site)
    z.append(site)
    ET.SubElement(robot.find("actuator"), "position", name="lift_drive", joint="lift",
                  kp="400", ctrlrange="-.025 .025", forcerange="-10 10")
    robot.write(path, encoding="utf-8")
    project.data["base"]["euler"][2] = .4
    project.save()
    return project


def pose(s):
    return np.array(s.pose()["pos"])


def inspect_headless(project, axis, name, report, jaw=""):
    with Session(project) as session:
        jog = Jog(session)
        jog.arm([], .15, world=WorldMapping(jaw_joint=jaw))
        jog.poll(PadState())
        start = pose(session)
        for _ in range(5):
            session.advance(10)
            jog.poll(PadState({}, True))
        assert session.command_timestamp is None and np.linalg.norm(pose(session)-start) < 1e-8
        before = session.joints()
        flags = {axis:1.}
        if jaw:
            flags["RY"] = -.5
        for _ in range(25):
            session.advance(10)
            jog.poll(PadState(flags, True))
            assert jog.phase == "active", jog.reason
        delta = (pose(session)-start)*1000
        dimension = {"LX":0, "LY":1, "RT-LT":2}[axis]
        assert 12 < delta[dimension] < 19 and np.linalg.norm(np.delete(delta, dimension)) < 1., delta
        if jaw:
            assert session.joints()[jaw]["value"] < before[jaw]["value"]-.001
        jog.poll(PadState())
        assert jog.phase == "neutral" and not jog.moving
        stamp = session.command_timestamp
        jog.poll(PadState(flags,True))
        assert session.command_timestamp == stamp
        jog.poll(PadState())
        assert jog.phase == "ready"
        report[name] = {"requested_axis":axis, "actual_dxyz_mm":delta.tolist(), "sim_s":.5,
                        "center_no_writes":True, "release_and_rearm":True}
        if jaw:
            report[name]["jaw_feedback_mm"] = [before[jaw]["value"]*1000, session.joints()[jaw]["value"]*1000]


def rejected(project, flags, message, report):
    with Session(project) as session:
        jog = Jog(session)
        jog.arm([], .15, world=WorldMapping())
        jog.poll(PadState())
        p = pose(session)
        session.advance(10)
        jog.poll(PadState(flags, True))
        assert jog.phase == "off" and message in jog.reason and session.command_timestamp is None, jog.reason
        report[message] = {"reason":jog.reason, "delta_mm":float(np.linalg.norm(pose(session)-p)*1000)}


def ui_check(project, dimension, positive_key, report):
    window = MainWindow(project)
    window.show()
    W.QApplication.processEvents()
    window.physics_timer.stop()
    window.display_timer.stop()
    window.findChild(G.QAction,"action_gamepad").trigger()
    pad = window.workbenches["gamepad"]
    W.QApplication.processEvents()
    assert not pad.mode.currentIndex()
    pad.mode.setCurrentIndex(1)
    pad.save_button.click()
    modefile = json.loads((project.root / "input/gamepad.json").read_text(encoding="utf8"))
    assert modefile["mode"] == "world"
    session = window.session
    session.teach.start()
    pad.start_button.click()
    pad.frequency.stop()
    assert pad.jog.phase == "ready", pad.status.text()
    p = pose(session)
    QTest.keyPress(pad.keyboard, Qt.Key_Space)
    QTest.keyPress(pad.keyboard, positive_key)
    for _ in range(15):
        session.advance(10)
        pad.poll()
    QTest.keyRelease(pad.keyboard, positive_key)
    QTest.keyRelease(pad.keyboard, Qt.Key_Space)
    pad.poll()
    delta = (pose(session)-p)*1000
    assert delta[dimension] > 6. and np.linalg.norm(np.delete(delta, dimension)) < 1., delta
    assert "TCP" in pad.world_controls.feedback.text()
    assert pad.grab().save(str(APP / f"evidence/gamepad-world-{dimension}.png"))
    pad.release_control()
    pad.source.setCurrentIndex(pad.source.findData("snapshot"))
    writer = Publisher(pad.project_input)
    writer.publish({},False)
    pad.start_button.click()
    pad.frequency.stop()
    assert pad.jog.phase == "ready"
    writer.publish({("LX","LY","RT-LT")[dimension]:1},True)
    session.advance(10)
    pad.poll()
    assert pad.jog.moving
    sleep(.28)
    session.advance(10)
    pad.poll()
    assert pad.jog.phase == "off" and "过期" in pad.status.text()
    assert not pad.jog.moving
    stamp = session.command_timestamp
    writer.publish({"LX":1},True)
    pad.poll()
    assert stamp == session.command_timestamp
    report[f"Qt_world_{'XYZ'[dimension]}"] = {"dxyz_mm":delta.tolist(), "status_after_dropout":pad.status.text(),
                                              "mapping_saved": True}
    path = session.teach.stop()
    changes = teach_segments(path)[0]["changes"]
    assert changes >= 15
    script = export_teach(project, path, name="world_jog_take")
    actual = session.engine.data
    with Session(project) as replay:
        execute_script(script,replay,project.root)
        error = max(float(np.max(np.abs(getattr(replay.engine.data, name) - getattr(actual, name))))
                    for name in ("qpos", "qvel", "ctrl"))
        assert error == 0., error
        report[f"Qt_world_{'XYZ'[dimension]}"].update(teach_target_changes=changes, teach_replay_max_error=error)
    window.close()


def main():
    app = W.QApplication.instance() or W.QApplication([])
    report = {}
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        axes3 = xyz_fixture(root)
        r2 = Project.open(APP / "examples/Arm500_R2").save_as(root / "R2")
        xy = Project.open(APP / "examples/xy_obstacle")
        inspect_headless(r2, "LX", "R2_X", report, "jaw")
        inspect_headless(r2, "LY", "R2_Y", report)
        inspect_headless(axes3, "RT-LT", "XYZ_Z", report)
        inspect_headless(axes3, "LX", "rotated_XYZ_X", report)
        rejected(r2, {"RT-LT":1}, "世界方向", report)
        rejected(xy, {"LX":-1}, "限位", report)
        rejected(Project.open(APP/"examples/bench"), {"LX":1}, "奇异", report)
        with Session(axes3) as session:
            jog = Jog(session)
            jog.arm([], .15, world=WorldMapping(speed=.15))
            jog.poll(PadState())
            p = pose(session)
            session.advance(60)
            jog.poll(PadState({"LX":1, "RT-LT":1}, True))
            target = {n:j["target"] for n,j in session.joints().items() if j["target"] is not None}
            step = np.linalg.norm(np.array(session.engine.forward(target)["pos"]) - p)
            assert .0019 < step <= .00200001, step
            report["diagonal_long_frame_mm"] = step * 1000
            session.schedule([(.1, {"lift": .001})])
            jog.poll(PadState({"RT-LT":1}, True))
            assert jog.phase == "off" and session.trajectory_active
            report["external_trajectory_retained"] = True
        ui_check(r2, 1, Qt.Key_W, report)
        ui_check(axes3, 2, Qt.Key_E, report)
    (APP/"evidence/gamepad-world.json").write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf8")
    print(json.dumps(report,ensure_ascii=False))
    app.quit()


if __name__ == "__main__":
    main()
