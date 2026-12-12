"""软件摇杆 → 真实示教事件 → 路点/Python → 编辑器 F5，逐物理步独立复核。"""
import argparse
import json
from math import pi, sin
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import numpy as np
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
from desktop import await_condition
from studio.control import Session
from studio.gamepad import Binding, Jog, PadState
from studio.project import Project
from studio.teach import export_teach
from studio.teach_keyframes import Recording, TeachingModel
from studio.ui import MainWindow
from studio.waypoints import export_script
from studio.workbench_teach import TeachExportDialog


def state(session):
    data = session.engine.data
    joints = session.joints()
    return (np.r_[data.qpos, data.qvel, data.ctrl],
            [j["target"] for j in joints.values() if j["target"] is not None],
            [j["value"] for j in joints.values() if j["target"] is not None],
            session.pose()["pos"])


def record(s):
    log = s.teach.start()
    jog = Jog(s)
    jog.arm([Binding("LX", "J1", .85), Binding("LY", "J2", .7)], .04)
    jog.poll(PadState())
    assert jog.phase == "ready"
    for i in range(100):
        s.advance(10)
        # 长动作中叠加交替小幅扰动，包含同步变向和不等幅的两轴目标。
        axes = {"LX": .72*sin(i*pi/50)+.13*(-1)**i,
                "LY": -.68*sin(i*pi/65)-.1*(-1)**i}
        jog.poll(PadState(axes, True))
        assert jog.phase == "active"
    jog.release()
    s.advance(120)
    s.pause()
    s.teach.stop()
    return log


def rejects(call):
    try:
        call()
    except ValueError:
        return
    raise AssertionError("未拒绝非法输入")


def convert(host, log, screenshot, direct):
    action = host.findChild(G.QAction, "action_export_teach")
    result, errors = {}, []

    def visit():
        dialog = W.QApplication.activeModalWidget()
        try:
            assert isinstance(dialog, TeachExportDialog)
            panel = dialog.fit
            await_condition(lambda: panel.send.isEnabled(), "示教提取失败")
            assert dialog.path == log and not panel.slide.isEnabled()
            panel.radius.setValue(0)
            assert not panel.send.isEnabled()
            await_condition(lambda: panel.send.isEnabled(), "关闭平滑失败")
            plain = panel.preview
            assert max(v["peak"] for v in plain.stats.values()) <= .5+1e-9
            panel.radius.setValue(10)
            panel.radius.setValue(40)
            panel.lead.setValue(.4)
            await_condition(lambda: panel.send.isEnabled(), "重算失败")
            preview = panel.preview
            assert len(preview.keys) < len(plain.keys)
            assert len(preview.keys) < 50
            assert preview.plan.points[0][0] == .4
            assert max(v["fit_peak"] for v in preview.stats.values()) <= .5+1e-9
            panel.metrics.cellClicked.emit(1, 1)
            assert panel.axis.currentText() == "J2"
            assert panel.slider.value() == round(preview.stats["J2"]["peak_s"]/host.session.dt)
            result.update(preview=preview, no_smoothing_keys=len(plain.keys))
            if screenshot:
                QTest.qWait(70)
                assert dialog.grab().save(str(screenshot))
            if direct:
                panel.generate.click()
            else:
                panel.send.click()
            assert not dialog.isVisible(), dialog.message.text()
        except BaseException as exc:
            errors.append(exc)
            if dialog:
                dialog.reject()
    C.QTimer.singleShot(80, visit)
    action.trigger()
    if errors:
        raise errors[0]
    return result["preview"], result["no_smoothing_keys"]


def script_from_editor(host, preview):
    tool = host.workbenches["waypoints"]
    assert tool.isVisible() and tool.dirty
    assert tool.plan().points == preview.plan.points and not tool.path
    rows = tool.plan().points
    saved = host.project.root/"motions/手柄试教.waypoints.json"
    saved.parent.mkdir(exist_ok=True)
    assert tool.save_path(saved) and tool.open_path(saved)
    assert tool.plan().origin == preview.plan.origin
    tool.table.item(1, 1).setText("33.5")
    assert abs(np.rad2deg(tool.plan().points[1][1]["J1"])-33.5) < 1e-10
    with patch.object(W.QMessageBox, "question", return_value=W.QMessageBox.Cancel):
        assert not tool.import_teaching(preview.plan)
        assert tool.table.item(1, 1).text() == "33.5"
    number = tool.append_targets({"J1": .51})
    assert number == len(rows)+1 and tool.plan().points[-1][1] == {
        "J1": .51, "J2": host.session.joints()["J2"]["target"]}
    for bad in ({"jaw": .01}, {"J1": float("nan")}, {"J1": 1e6}, {}):
        rejects(lambda: tool.append_targets(bad))
        assert tool.table.rowCount() == number
    with patch.object(W.QMessageBox, "question", return_value=W.QMessageBox.Discard):
        assert tool.open_path(saved)
    tool.export_btn.click()
    assert tool.last_export.is_file()
    return tool.last_export


def run_f5(host, path, history):
    editor = host.show_tool("editor")
    editor.open_path(path)
    assert editor.path == path
    editor.window().activateWindow()
    editor.code.setFocus()
    await_condition(editor.code.hasFocus, "编辑器没有获得焦点", 3)
    QTest.qWait(40)
    host.session.reset()
    history.clear()
    host.script_clock.setChecked(True)
    host.physics_timer.start()
    try:
        QTest.keyClick(editor.code, C.Qt.Key_F5)
        await_condition(lambda: host.runner.active, "编辑器未启动 F5", 3)
        await_condition(lambda: not host.runner.active, "F5 未结束", 30)
        last = json.loads(Path(host.runner.last_record).read_bytes().splitlines()[-1])
        assert last["result"] == "脚本完成", (last, host.console.toPlainText())
    finally:
        host.physics_timer.stop()
    return tuple(np.array(col) for col in zip(*history))


def exercise(root, name, screenshot):
    project = Project.open(APP/"examples"/name).save_as(root/name)
    host = MainWindow(project)
    try:
        host.show()
        host.physics_timer.stop()
        host.display_timer.stop()
        W.QApplication.processEvents()
        s = host.session
        s.reset()
        history = []
        step = s.step

        def collect():
            step()
            history.append(state(s))

        s.step = collect
        profiles = sorted(getattr(s.engine, "_profiles", {}))
        if name == "V2_J1_J2" and profiles:
            hold = s.teach.start()
            s.set_target("J1", s.joints()["J1"]["value"])
            s.teach.stop()
            assert Recording.read(hold).summaries()[0]["changes"] == 1
        log = record(s)
        reference = tuple(np.array(col) for col in zip(*history))
        final = state(s)
        direct = name == "V1_B125"
        preview, without = convert(host, log, screenshot, direct)
        path = project.root/host.scripts.currentData() if direct else script_from_editor(host, preview)
        assert "KEYFRAMES = [" in path.read_text(encoding="utf-8")
        assert path.relative_to(project.root).as_posix() in Project.open(project.root).data["scripts"]
        assert s.clock > 0 and not s.trajectory_active
        np.testing.assert_array_equal(final[0], state(s)[0])
        np.testing.assert_array_equal(reference[1], preview.take.raw[1:])
        if name == "V1_B125":
            with Session.load(APP/"examples/V2_J1_J2") as other:
                rejects(lambda: Recording.read(log).take(TeachingModel.capture(other)))
        run = run_f5(host, path, history)
        lead = round(preview.plan.points[0][0]/s.dt)
        assert len(run[0]) == lead + len(reference[0]), (len(run[0]), len(reference[0]))
        received = run[1][lead:]
        np.testing.assert_allclose(received, preview.fitted[1:], rtol=0, atol=1e-10)
        error = np.rad2deg(received-reference[1])
        for i, axis in enumerate(preview.stats.values()):
            np.testing.assert_allclose([np.abs(error[:, i]).max(), np.sqrt(np.mean(error[:, i]**2))],
                                       [axis["peak"], axis["rms"]], atol=1e-8, rtol=0)
        feedback = np.rad2deg(run[2][lead:]-reference[2])
        tip = np.linalg.norm((run[3][lead:]-reference[3])*1000, axis=1)
        original = export_teach(project, log)
        exact = run_f5(host, original, history)
        np.testing.assert_array_equal(exact[0], reference[0])
        return dict(project=name, source="Jog / software PadState LX LY", hardware=False,
                    simulated_rate_profiles=profiles,
                    conversion="direct Python" if direct else "edit, save, reopen, export Python",
                    changes=Recording.read(log).summaries()[0]["changes"], physics_steps=len(reference[0]),
                    dt_s=s.dt, lead_s=lead*s.dt, zero_smoothing_points=without,
                    radius_ms=preview.radius_ms, points=len(preview.keys), tolerance_deg=.5,
                    predicted_target_errors=preview.stats,
                    f5_preview_max_difference_rad=float(np.abs(received-preview.fitted[1:]).max()),
                    f5_feedback_peak_deg=np.abs(feedback).max(axis=0).tolist(),
                    f5_tip_displacement_error_mm=dict(peak=float(tip.max()), end=float(tip[-1])),
                    original_f5_qpos_qvel_ctrl_max_difference=float(np.abs(exact[0]-reference[0]).max()))
    finally:
        with patch.object(W.QMessageBox, "question", return_value=W.QMessageBox.Discard):
            host.close()


def edges(root):
    project = Project.open(APP/"examples/Arm500_R2").save_as(root/"R2")
    with Session(project) as s:
        s.wait(.02)
        log = s.teach.start()
        s.set_target("jaw", .003)
        s.set_target("jaw", .004)
        s.wait(.1)
        s.set_target("jaw", .008)
        s.teach.stop()
        source = Recording.read(log)
        assert not source.summaries()[0]["reproducible"]
        snapshot = TeachingModel.capture(s)
        take = source.take(snapshot)
        assert take.tail and list(take.model["drives"]) == ["J1", "J2", "J3", "jaw"]
        assert len(take.raw) == 52 and np.all(take.raw[1:-1, 3] == .004)
        fit = take.extract(radius_ms=0, millimetres=.01)
        assert fit.stats["jaw"]["peak"] <= .01 and fit.plan.points[-1][1]["jaw"] == .008
        path = export_script(project, fit.plan)
        scope = {"arm": s}
        exec(compile(path.read_bytes(), str(path), "exec"), scope)
        assert s.joints()["jaw"]["target"] == .008
        rejects(lambda: take.extract(degrees=0))
        rejects(lambda: take.extract(radius_ms=-1))
        rejects(lambda: source.take(snapshot, segment=1))
        with Session.load(APP/"examples/V2_J1_J2") as foreign:
            rejects(lambda: source.take(TeachingModel.capture(foreign)))
        source.sections[0]["ended"] = False
        rejects(lambda: source.take(snapshot))
        s.reset()
        empty = s.teach.start()
        s.teach.stop()
        rejects(lambda: Recording.read(empty).take(snapshot))
        return dict(model="Arm500_R2", same_tick_last_wins=True, follow_joint_excluded=True,
                    off_reset=True, extra_tail_steps=1, jaw_endpoint_mm=8, incomplete_rejected=True,
                    wrong_model_rejected=True, empty_rejected=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--report", type=Path)
    parser.add_argument("--screenshot", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="示教 关键帧 ") as folder:
        root = Path(folder)
        os.environ["ARMSTUDIO_SETTINGS_DIR"] = str(root/"settings")
        app = W.QApplication([])
        if app.platformName() == "offscreen":
            font = Path(os.environ.get("WINDIR", "C:/Windows"))/"Fonts/msyh.ttc"
            if font.is_file():
                G.QFontDatabase.addApplicationFont(str(font))
                app.setFont(G.QFont("Microsoft YaHei UI", 9))
        app.setQuitOnLastWindowClosed(False)
        output = dict(v1=exercise(root, "V1_B125", None), v2=exercise(root, "V2_J1_J2", args.screenshot),
                      edges=edges(root))
    report = json.dumps(output, indent=2, ensure_ascii=False)
    if args.report:
        args.report.write_text(report+"\n", encoding="utf-8")
    print(report)
