"""通过普通 CLI、带记录 CLI 和 Qt 编辑器 F5 核对工程 Python 的动力学试走。"""
import argparse
import json
from math import radians
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
from checks.motion_trial import fixture, state, SLOW
from studio.control import Session
from studio.example_workspace import copy_template


POINTS = [(.8, {"J1": radians(10), "J2": radians(75)})]
PROGRAM = f'''import json
before = arm.state()
points = {POINTS!r}
limits = {SLOW!r}
fast = arm.preview_trajectory(points, max_samples=12)
if fast["ok"]:
    raise AssertionError("预期带载时会撞柱")
slow = arm.preview_trajectory(points, limits, max_samples=1)
after = arm.state()
for key in ("time", "tip", "joints", "command_timestamp"):
    assert after[key] == before[key], key
assert slow["ok"], (slow["code"],slow["message"],slow["steps"],slow["first_hit"],slow["first_limit"])
arm.trajectory(points, limits)
assert abs(arm.state()["time"] - before["time"] - slow["duration"]) < 1e-9
print("RESULT=" + json.dumps(dict(code=fast["code"], complete=fast["complete"], hit=fast["first_hit"],
    steps=fast["steps"], error_m=fast["end_error"], peak_speed=fast["peak_speed"],
    sample_count=len(fast["samples"]), limits_duration_s=slow["duration"],
    only_frame=slow["samples"][0]["step"], elapsed_live_before_submit=after["time"]-before["time"])))
'''


def summary(lines):
    return json.loads(next(line.split("RESULT=", 1)[1] for line in lines if "RESULT=" in line))


def direct(project):
    with Session(project) as s:
        before = state(s)
        for count in (0, 1, 2, 5, 12, 600):
            r = s.preview_trajectory(POINTS, max_samples=count)
            assert r["code"] == "collision" and r["complete"] and not r["ok"]
            assert r["first_hit"]["step"] == 472 and abs(r["first_hit"]["time"] - .944) < 1e-12
            assert not r["first_limit"] and r["end_error"] > 0
            frames = r["samples"]
            assert len(frames) <= count
            if frames:
                assert frames[-1]["step"] == 575 and set(frames[-1]["feedback"]) == {"J1", "J2"}
            if count > 1:
                assert frames[0]["time"] == 0 and all(b["time"] > a["time"] for a,b in zip(frames,frames[1:]))
            if count >= 6:
                assert any(f["step"] == 472 for f in frames)
            assert r["units"]["joint_speed"]["J1"] == "rad/s" and r["units"]["speed"] == "m/s"
            json.dumps(r, allow_nan=False)
        invalid = s.preview_trajectory([(1, {"missing": .1})])
        assert invalid["code"] == "error" and not invalid["complete"]
        for bad in (-1, True, 601):
            try:
                s.preview_trajectory(POINTS, max_samples=bad)
            except ValueError as exc:
                assert "max_samples" in str(exc)
            else:
                raise AssertionError(bad)
        assert state(s) == before
        extreme = dict(speed_rad_s=radians(3600), acceleration_rad_s2=radians(36000),
                       torque_nm=3., backlash_rad=0.)
        s.transmission(dict(payload_kg=5., J1=extreme, J2=extreme))
        limit = s.preview_trajectory([(.1, {"J1": radians(118), "J2": radians(160)})], settle_s=2.)
        assert limit["first_limit"]["joint"] == "J2" and limit["first_limit"]["excess"] > 0
        assert "rad" == limit["units"]["joint_position"]["J2"] and not limit["ok"]
        return dict(display_caps=[0, 1, 2, 5, 12, 600], complete_physics_steps=r["steps"],
                    live_integration_state_commands_and_files_unchanged=True, invalid=invalid["message"],
                    first_limit=limit["first_limit"])


def terminal(project, script, record):
    python = Path(sys.executable).with_name("python.exe") if os.name=="nt" else Path(sys.executable)
    args = [str(python), "-B", "-X", "utf8", str(APP/"main.py"), str(project.root/"project.json"),
            "--script", script.relative_to(project.root).as_posix()]
    if record:
        args.append("--record")
    done = subprocess.run(args, encoding="utf8", capture_output=True, timeout=45, cwd=APP,
                          env=dict(os.environ, PYTHONIOENCODING="utf-8"),
                          creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
    assert done.returncode == 0, done.stdout + done.stderr
    return summary(done.stdout.splitlines())


def slide():
    with Session.load(APP/"examples/xy_obstacle") as session:
        r = session.preview_trajectory([(.3, {"x": .01})], max_samples=1)
        assert r["units"]["joint_position"]["x"] == "m" and r["units"]["joint_speed"]["x"] == "m/s"
        assert r["complete"] and set(r["samples"][0]["feedback"]) == {"x", "y"}
        return r["units"]


def desktop(project, script, folder):
    os.environ["ARMSTUDIO_SETTINGS_DIR"] = str(folder/"界面设置")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6 import QtCore as C, QtWidgets as W
    from PySide6.QtTest import QTest
    from checks.desktop import await_condition
    from studio.ui import MainWindow
    from studio.workbench_editor_api import ApiReference

    app = W.QApplication.instance() or W.QApplication(["script-preview"])
    win = MainWindow(project)
    win.show()
    ed = win.show_tool("editor")
    runner = win.runner

    def press(key, modifiers=C.Qt.NoModifier):
        ed.window().activateWindow()
        ed.code.setFocus()
        await_condition(ed.code.hasFocus, "编辑器未获焦点")
        QTest.keyClick(ed.code, key, modifiers)

    def run(path):
        ed.open_path(path)
        press(C.Qt.Key_F5)
        await_condition(lambda: runner.active, "F5 未启动")

    def finish():
        await_condition(lambda: not runner.active, "F5 未结束", 30)
        rows = [json.loads(s) for s in runner.last_record.read_text("utf8").splitlines()]
        assert rows[-1]["result"] == "脚本完成", (rows[-1], ed.output.toPlainText()[-1400:])
        return [r["text"] for r in rows if r["event"] == "output"]

    try:
        # 先从编辑器的 F1 插入当前工程适用的只读样例并实际运行。
        f1 = project.root/"scripts"/"从接口页插入.py"
        f1.write_text("# 插入当前工程的示例\n", encoding="utf8")
        ed.open_path(f1)
        found = {}
        def insert_example():
            dlg = W.QApplication.activeModalWidget()
            if not isinstance(dlg, ApiReference):
                return
            dlg.search.setText("arm.preview_trajectory(")
            found["count"] = dlg.list.count()
            found["source"] = dlg.source.toPlainText()
            dlg.insert.click()
        C.QTimer.singleShot(40, insert_example)
        ed.actions["reference"].trigger()
        assert found["count"] == 1 and found["source"] in ed.code.toPlainText()
        win.script_clock.setChecked(True)
        press(C.Qt.Key_F5)
        await_condition(lambda: runner.active, "F1 样例未启动")
        assert any("末端峰值误差 m" in t for t in finish())
        assert win.session.clock == 0

        long_script = project.root/"scripts"/"长试走.py"
        long_script.write_text('arm.start()\nr = arm.preview_trajectory([(150., {"J1": .4})])\n'
                               'print("OLD_RETURNED", r["code"])\n', encoding="utf8")
        win.script_clock.setChecked(False)
        run(long_script)
        await_condition(lambda: runner.preview_job is not None, "没有收到长试走请求")
        old = runner.preview_job
        t0 = win.session.clock
        q0 = win.session.engine.data.qpos.copy()
        beats = []
        timer = C.QTimer(win)
        timer.setInterval(12)
        timer.timeout.connect(lambda: beats.append(monotonic()))
        timer.start()
        await_condition(lambda: len(beats) >= 4, "试走阻塞了界面", 2)
        timer.stop()
        assert old.is_alive() and win.session.clock == t0
        assert (win.session.engine.data.qpos == q0).all()
        press(C.Qt.Key_F5, C.Qt.ShiftModifier)
        await_condition(lambda: not runner.active, "Shift+F5 没有中止脚本")
        assert runner.last_result == "已中止脚本"
        old_log = runner.last_record
        win._transport("reset")
        win.script_clock.setChecked(True)
        run(script)
        log = finish()
        result = summary(log)
        assert "OLD_RETURNED" not in str(log)
        old.join(2)
        assert not old.is_alive() and old.result["code"] == "cancelled" and runner.preview_job is None
        assert runner.last_record != old_log
        old_events = [json.loads(s) for s in old_log.read_text("utf8").splitlines()]
        assert all("OLD_RETURNED" not in r["text"] for r in old_events if r["event"] == "output")
        # 在副本计算期间，手动在原现场单步。恢复 GUI 后不得将旧副本结果当作新现场的许可。
        changed = project.root/"scripts"/"手动单步.py"
        changed.write_text('arm.pause()\ntry:\n    arm.preview_trajectory([(4., {"J1": .4})])\n'
                           'except ValueError as exc:\n    print(str(exc))\nelse:\n'
                           '    raise AssertionError("现场已改变")\n', encoding="utf8")
        run(changed)
        await_condition(lambda: runner.preview_job is not None, "现场变化试验未开始")
        win._transport("step")
        win._transport("start")
        assert any("原现场已改变" in text for text in finish())
        return dict(platform=app.platformName(), f1_example_ran=True, long_trial_clock_s=t0,
                    gui_heartbeats=len(beats), heartbeat_window_ms=round((beats[-1]-beats[0])*1000),
                    cancelled_at_step=old.result["steps"], old_result_delivered=False, restarted_f5=result,
                    manual_step_invalidated_pending_preview=True)
    finally:
        runner.stop()
        win.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="arm-script-preview-") as tmp:
        folder = Path(tmp)
        project = copy_template(APP/"examples/V2_J1_J2", folder/"个人试走工程", prepare=fixture)
        script = project.root/"scripts"/"先试走再执行.py"
        script.write_text(PROGRAM, encoding="utf8")
        info = {"direct": direct(project), "slide_units": slide(), "cli": terminal(project, script, False),
                "cli_record": terminal(project, script, True), "editor": desktop(project, script, folder)}
        assert info["cli"] == info["cli_record"] == info["editor"]["restarted_f5"]
    body = json.dumps(info, ensure_ascii=False, indent=2)
    if args.report:
        args.report.write_text(body+"\n", encoding="utf8")
    print(body)


if __name__ == "__main__":
    main()
