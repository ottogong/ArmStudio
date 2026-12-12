"""V2 齿轮相位、限矩、负载、回放和日常工程入口的独立实测。"""
import argparse
from contextlib import closing
from hashlib import sha256
import json
from math import atan2, cos, degrees, radians, sin
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic
import xml.etree.ElementTree as ET

import cv2
import mujoco as mj
import numpy as np

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
from studio import checkpoint
from studio.control import Session
from studio.example_workspace import copy_template, ensure_example_workspace
from studio.motion_replay import MotionReplay, start_metadata
from studio.project import Project
from studio.transmission import settings


SOURCE = APP / "examples/V2_J1_J2"
AXES = ("J1", "J2")
DAILY = "scripts/02_transmission.py"


def phase_errors(engine):
    """独立测小轮紧定螺钉的方位，并核对齿轮网格自身的转角。"""
    m, d = engine.model, engine.data
    errors = []
    for n, pivot in zip(AXES, ((0., -.045), (.255, 0.))):
        k = m.joint(n).qposadr[0]
        expected = -(56 / 16) * float(d.qpos[k] - m.qpos0[k])
        screw = m.geom(n + "_pinion_M3x6_visual").id
        parent = m.geom_bodyid[screw]
        R = d.xmat[parent].reshape(3, 3)
        start = m.geom_pos[screw, :2] - pivot
        now = ((d.geom_xpos[screw] - d.xpos[parent]) @ R)[:2] - pivot
        assert abs(np.linalg.norm(start) - np.linalg.norm(now)) < 1e-12
        measured = atan2(*now[::-1]) - atan2(*start[::-1])
        diff = measured - expected
        errors.append(abs(atan2(sin(diff), cos(diff))))
        gear = m.geom(n + "_A03_pinion16_visual").id
        home = np.empty(9)
        mj.mju_quat2Mat(home, m.geom_quat[gear])
        rot = R.T @ d.geom_xmat[gear].reshape(3, 3) @ home.reshape(3, 3).T
        diff = atan2(rot[1, 0], rot[0, 0]) - expected
        errors.append(abs(atan2(sin(diff), cos(diff))))
    assert max(errors) < 1e-9, errors
    return max(errors)


def views(engine):
    m, d = engine.model, engine.data
    u = m.body("upper").id
    look = d.xpos[u] + d.xmat[u].reshape(3, 3) @ [.26, 0., -.013]
    angles = [(90, -67, [0., -.19, .16]), (degrees(d.qpos[0]), 57, look)]
    return np.hstack([engine.render(460, 300, az, el, .105, at, axes=False, trail=False)
                      for az, el, at in angles])


def mechanics(p, out):
    with Session(p) as s:
        engine = s.engine
        assert tuple(s.joints()) == AXES
        assert engine.model.nq == engine.model.nu == engine.model.nv == 2
        assert engine.model.nuserdata == 6
        before = views(engine)
        base = s.transmission()
        dt = s.dt
        positions = []
        phases = []
        s.set_target("J1", radians(55))
        s.set_target("J2", radians(75))
        for i in range(1000):
            if i == 500:
                moved = views(engine)
                assert np.mean(abs(moved.astype(float) - before)) > 1
                if out:
                    cv2.imencode(".png", np.vstack([before, moved])[:, :, ::-1])[1].tofile(
                        out.with_name(out.stem + "-gears.png"))
                turned = [degrees(s.joints()[n]["drive"]["pinion_delta"]) for n in AXES]
                assert turned[0] < -70 and turned[1] > 60
                s.set_target("J1", radians(30))
                s.set_target("J2", radians(95))
            s.step()
            j = s.joints()
            phases.append(phase_errors(engine))
            positions.append([[j[n]["drive"][key] for key in (
                "rate_target", "rate_velocity", "lost_angle", "joint_effort")] for n in AXES])
        pos, speed, lost, torque = np.array(positions).transpose(2, 0, 1)
        np.testing.assert_allclose(np.diff(pos, axis=0)/dt, speed[1:], atol=1e-10)
        peak = np.max(abs(speed), axis=0)
        accel = np.max(abs(np.diff(speed, axis=0))/dt, axis=0)
        assert np.max(peak) <= radians(80) + 1e-8 and np.min(peak) > radians(60)
        np.testing.assert_allclose(accel, radians(240), atol=1e-9)
        np.testing.assert_allclose(np.ptp(lost, axis=0), .15 / 35, atol=1e-10)
        assert abs(torque).max() <= 1.1 + 1e-9
        s.transmission({"payload_kg": .2, "J1": {"backlash_rad": 0., "torque_nm": .45}})
        assert s.engine.model.nq == s.engine.model.nu == 2
        load = s.engine.model.body("__studio_tip_load").id
        assert s.engine.model.body_mass[load] == .2
        np.testing.assert_allclose(s.engine.data.xpos[load], s.pose()["pos"])
        s.set_target("J1", radians(55))
        s.wait(.17)
        assert s.joints()["J1"]["drive"]["lost_angle"] == 0
        snapshot = p.root/"齿隙现场.armstate"
        checkpoint.save(s, snapshot)
        with s.fork() as fork, checkpoint.open_checkpoint(s, snapshot) as restored:
            for sim in (s, fork, restored):
                sim.wait(.13)
                assert sim.joints()["J1"]["drive"]["peak_abs_effort"] == .45
            for clone in (fork, restored):
                for field in ("qpos", "qvel", "ctrl", "userdata"):
                    np.testing.assert_array_equal(getattr(s.engine.data, field), getattr(clone.engine.data, field))
        hold = s.joints()["J1"]["value"]
        s.set_target("J1", hold)
        s.step()
        drive = s.joints()["J1"]["drive"]
        assert drive["rate_velocity"] == 0 and drive["servo_target"] == hold
        for bad in ({"payload_kg": -1}, {"J2": {"torque_nm": 3.1}},
                    {"J1": {"speed_rad_s": float("nan")}}, {"J1": {"backlash_rad": -.01}},
                    {"J2": {"acceleration_rad_s2": 0.}}, {"J3": {}}):
            old = s.clock, s.transmission()
            try:
                s.transmission(bad)
            except ValueError:
                assert old == (s.clock, s.transmission())
            else:
                raise AssertionError(bad)
        assert base["payload_kg"] == Project.open(p.root).data["transmission"]["payload_kg"] == 0
        from studio.editor_api import example
        with s.fork() as snippet_session:
            fragment = example("transmission", snippet_session)
            scope = {"arm": snippet_session, "print": lambda *args: None}
            before = snippet_session.reset_generation
            exec(fragment, scope)
            trial = fragment.replace("try_slow_j1 = False", "try_slow_j1 = True")
            try:
                exec(trial, scope)
            except ValueError as exc:
                assert "0 g 裸臂" in str(exc)
            else:
                raise AssertionError("编辑器限速示例覆盖了已有载荷")
            assert snippet_session.reset_generation == before and snippet_session.transmission()["payload_kg"] == .2
            bare = snippet_session.transmission({"payload_kg": 0.})
            exec(trial, scope)
            assert snippet_session.transmission() == settings({"J1": {"speed_rad_s": radians(18)}}, bare)
        return dict(axes=AXES, physics_steps=len(positions), dt_s=dt, max_phase_error_rad=max(phases),
                    pinion_at_1s_deg=turned, backlash_deg=np.degrees(np.ptp(lost, axis=0)).tolist(),
                    peak_command_deg_s=np.degrees(peak).tolist(), peak_accel_deg_s2=np.degrees(accel).tolist(),
                    joint_peak_nm=np.max(abs(torque), axis=0).tolist(), held_command_deg=degrees(hold),
                    runtime_unchanged_on_invalid=6, fork_and_checkpoint_exact=True,
                    optional_tip_mass_kg=.2, optional_mass_at_tip=True)


def legacy(temp):
    p = copy_template(SOURCE, temp/"旧个人工程")
    p.data.pop("transmission")
    p.data["scripts"] = p.data["scripts"][:1]
    robot = p.root/p.data["robot"]
    xml = ET.parse(robot)
    for owner in xml.iter():
        for child in list(owner):
            if "pinion_index" in child.get("name", ""):
                owner.remove(child)
    xml.write(robot, encoding="utf8", xml_declaration=True)
    p.save()
    record = temp/"旧归档.jsonl"
    with Session(p) as s:
        assert not s.transmission()["enabled"] and s.engine.model.nuserdata == 0
        rows = [dict(event="start", **start_metadata(s.engine, record))]
        s.set_target("J1", radians(55))
        assert s.engine.data.ctrl[0] == radians(55)
        for _ in range(3):
            rows.append(dict(event="sample", t=s.clock, qpos=s.engine.data.qpos.tolist(), tip=s.pose()))
            s.wait(.2)
        record.write_text("".join(json.dumps(r)+"\n" for r in rows), encoding="utf8")
    with closing(MotionReplay(record)) as playback:
        playback.seek(0, .3)
        assert playback.state()["interpolated"]
        views(playback._engine)
        phase_errors(playback._engine)
        assert playback.info["nq"] == 2
    return p


def recorded(log, initial):
    rows = [json.loads(line) for line in log.read_bytes().splitlines()]
    assert rows[-1]["result"] == "脚本完成"
    assert rows[0]["script_clock"] == "command"
    configs = [r["transmission"] for r in rows if r["event"] == "reset"]
    base = settings({"enabled": True, "J1": {"speed_rad_s": radians(80), "torque_nm": 1.1}}, initial)
    assert configs == [base, settings({"J1": {"speed_rad_s": radians(18)}}, base),
                       settings({"J1": {"torque_nm": .45}}, base), initial]
    assert initial["payload_kg"] == 0
    with closing(MotionReplay(log)) as playback:
        assert mj.mj_name2id(playback._engine.model, mj.mjtObj.mjOBJ_BODY, "__studio_tip_load") == -1
        assert playback.state()["transmission"] == initial
        sections = [i for i, item in enumerate(playback.segments) if item["end"] > 1.5]
        assert len(sections) == 3
        for i, profile in zip(sections, configs):
            playback.seek(i, .23)
            assert playback.state()["transmission"] == profile
            playback.render(240, 160, 90, -60, .25, [0, -.195, .165], axes=False)
            phase_errors(playback._engine)

    # The start archive and each reset define the effective profile for every ensuing sample.
    active = initial
    samples = 0
    for row in rows:
        if row["event"] == "reset":
            active = row["transmission"]
        if row["event"] == "sample":
            samples += 1
            assert active["payload_kg"] == 0 and row["joints"].keys() == set(AXES)
            for axis, joint in row["joints"].items():
                limit = active[axis]["torque_nm"]
                assert joint["drive"]["actuator_limits"] == [-limit, limit]
                assert abs(joint["drive"]["rate_velocity"]) <= active[axis]["speed_rad_s"] + 1e-10
    assert samples >= 3 * 31
    assert [r["name"] for r in rows if r["event"] == "marker"] == [
        "裸臂基准", "仅降低 J1 输出限速", "仅降低 J1 输出限矩"]
    measures = [r for r in rows if r["event"] == "measurement"]
    assert len(measures) == 3 * 4 * 80
    angles = [r["value"] for r in measures if r["name"] == "肩轴位置" and abs(r["t"] - .2) < .0001]
    assert len(angles) == 3 and angles[0] > angles[1] > angles[2]
    series = [[r["t"], r["name"], r["unit"], r["value"]] for r in measures]
    feedback = [[r["t"], r["qpos"], [r["joints"][a]["target"] for a in AXES], r["tip"]["pos"]]
                for r in rows if r["event"] == "sample" and r["t"] > 0]
    return dict(measurements=len(measures), trials=len(sections), J1_at_200ms_deg=angles,
                zero_payload_samples=samples, effective_profiles=configs,
                measurements_sha256=sha256(json.dumps(series).encode()).hexdigest(),
                feedback_sha256=sha256(json.dumps(feedback).encode()).hexdigest(),
                stdout=[r["text"] for r in rows if r["event"] == "output"])


def desktop(temp, p, old, out):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6 import QtCore as C, QtGui as G, QtWidgets as W, QtTest as T
    from studio.recent_projects import RecentProjects
    from studio.ui import MainWindow
    app = W.QApplication.instance() or W.QApplication([])
    for f in ("msyh.ttc", "msyhbd.ttc", "consola.ttf"):
        G.QFontDatabase.addApplicationFont("C:/Windows/Fonts/" + f)
    app.setFont(G.QFont("Microsoft YaHei", 9))
    recent = RecentProjects(temp/"用户"/"recent.json")
    win = MainWindow(p, recent=recent)
    win.show()
    try:
        index = win.scripts.findData(DAILY)
        assert index >= 0
        win.scripts.setCurrentIndex(index)
        win.script_clock.setChecked(True)
        initial = win.session.transmission()
        editor = win.show_tool("editor")
        editor.activateWindow()
        editor.code.setFocus()
        T.QTest.qWait(150)
        T.QTest.keyClick(editor.code, C.Qt.Key_F5)
        assert win.runner.active, win.console.toPlainText()
        limit = monotonic() + 65
        while win.runner.active and monotonic() < limit:
            T.QTest.qWait(15)
        assert win.runner.last_result == "脚本完成", win.console.toPlainText()
        trial = recorded(win.runner.last_record, initial)
        assert win.session.transmission() == initial and win.session.clock == 0
    finally:
        win.close()
    win = MainWindow(old, recent=recent)
    win.show()
    errors = []

    def select():
        dlg = app.activeModalWidget()
        try:
            assert dlg.objectName() == "transmissionDialog"
            enabled = dlg.findChild(W.QCheckBox, "transmissionEnabled")
            assert not enabled.isChecked()
            enabled.click()
            dlg.findChild(W.QDoubleSpinBox, "J2_speed_rad_s").setValue(60.)
            dlg.findChild(W.QDoubleSpinBox, "payloadGrams").setValue(200.)
            if out:
                assert dlg.grab().save(str(out.with_suffix(".png")))
            dlg.findChild(W.QPushButton, "applyTransmission").click()
            assert not dlg.isVisible()
        except BaseException as exc:
            errors.append(exc)
            if dlg:
                dlg.reject()

    try:
        C.QTimer.singleShot(120, select)
        win.findChild(G.QAction, "action_transmission").trigger()
        if errors:
            raise errors[0]
        with Session(Project.open(old.root)) as s:
            config = s.transmission()
            assert config == win.session.transmission() and config["enabled"]
            assert config["payload_kg"] == .2 and config["J2"]["speed_rad_s"] == radians(60)
            assert config["J1"]["backlash_rad"] == .15/35
        return dict(platform=app.platformName(), old_project_saved_reopened=True,
                    old_two_coordinate_archive_interpolated=True, desktop_script=trial)
    finally:
        win.close()


def cli(p, *, expect_loaded=False):
    before = set((p.root/"runs").glob("*.jsonl"))
    python = Path(sys.executable)
    if python.name.lower() == "pythonw.exe":
        python = python.with_name("python.exe")
    run = subprocess.run([str(python), "-B", "-X", "utf8", str(APP/"main.py"), str(p.root/"project.json"),
                          "--no-render", "--record", "--script", DAILY], capture_output=True,
                         encoding="utf8", timeout=90)
    new, = set((p.root/"runs").glob("*.jsonl")) - before
    if expect_loaded:
        rows = [json.loads(line) for line in new.read_bytes().splitlines()]
        assert run.returncode != 0 and "端面附加质量设为 0 g" in run.stdout + run.stderr
        assert not any(r["event"] in {"reset", "measurement", "marker"} for r in rows)
        assert all(r["t"] == 0 for r in rows)
        return
    assert run.returncode == 0, run.stdout + run.stderr
    return recorded(new, settings(p.data["transmission"]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, help="可选 JSON 和同目录实际截图")
    out = parser.parse_args().report
    if out:
        out.parent.mkdir(exist_ok=True, parents=True)
    with TemporaryDirectory(prefix="V2 齿轮试验 ") as root:
        folder = Path(root)
        project = copy_template(SOURCE, folder/"试验副本")
        protected = [project.root/name for name in ("project.json", project.data["robot"], DAILY)]
        originals = [path.read_bytes() for path in protected]
        report = dict(mujoco=mj.__version__, mechanics=mechanics(project, out),
                      ui=desktop(folder, project, legacy(folder), out))
        report["command_line"] = cli(project)
        for key in ("measurements_sha256", "feedback_sha256", "effective_profiles"):
            assert report["command_line"][key] == report["ui"]["desktop_script"][key]
        assert originals == [path.read_bytes() for path in protected]

        # A separately configured load remains an opt-in experiment in its existing private copy.
        personal = Project.open(ensure_example_workspace(SOURCE, folder/"老用户"))
        personal.data["transmission"] = {"enabled": True, "payload_kg": .2}
        personal.save()
        manifest_before = (personal.root/"project.json").read_bytes()
        cli(personal, expect_loaded=True)
        assert (personal.root/"project.json").read_bytes() == manifest_before
        script = personal.root/DAILY
        customized = script.read_bytes() + "\n# 我的旧载荷试验\n".encode()
        script.write_bytes(customized)
        reopened = ensure_example_workspace(SOURCE, folder/"老用户")
        assert reopened.read_bytes() == manifest_before and script.read_bytes() == customized
        report["personal_files_preserved"] = True
        report["loaded_start_declined_before_step_or_reset"] = True
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if out:
        out.write_text(text+"\n", encoding="utf8")
    print(text)
