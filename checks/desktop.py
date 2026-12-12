"""在可见的 Windows Qt 窗口驱动实际操作；文件选择器使用指定测试路径。"""
import json
import math
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest
from studio.project import Project
from studio.ui import MainWindow


def await_condition(check, note, seconds=18):
    # Enter Qt's ordinary event loop while the worker runs, as the application does.
    # Repeated QTest.qWait can starve a Python computation thread on Windows.
    if check():
        return
    loop=C.QEventLoop()
    tick=C.QTimer(interval=15)
    error=[]
    ready=False
    def probe():
        nonlocal ready
        try:
            ready=bool(check())
            if not ready:
                return
        except BaseException as exc:
            error.append(exc)
        loop.quit()
    tick.timeout.connect(probe)
    deadline=C.QTimer(singleShot=True,interval=max(1,round(seconds*1000)))
    deadline.timeout.connect(loop.quit)
    tick.start()
    deadline.start()
    loop.exec()
    tick.stop()
    deadline.stop()
    if error:
        raise error[0]
    if not ready:
        raise AssertionError(note)


def action(win, name):
    win.findChild(G.QAction, "action_" + name).trigger()
    QTest.qWait(35)


def click(win, name):
    widget = win.findChild(W.QPushButton, name)
    assert widget and widget.isEnabled(), name
    QTest.mouseClick(widget, C.Qt.MouseButton.LeftButton)


def capture(win, filename):
    QTest.qWait(140)
    assert win.isVisible() and not win.viewport.image.isNull() and not win._render_failed
    assert win.grab().save(str(ROOT / "evidence" / filename))


def results(win):
    rows = [json.loads(s) for s in win.runner.last_record.read_text(encoding="utf8").splitlines()]
    assert rows[-1]["event"] == "end", rows[-1]
    return rows


def run_selected(win):
    click(win, "runScript")
    assert win.runner.active
    await_condition(lambda: not win.runner.active, "脚本未结束")
    rows = results(win)
    assert rows[-1]["result"] == "脚本完成", win.console.toPlainText()
    return rows


def run(app, tmp):
    bench = ROOT / "examples/bench"
    project = tmp / "桌面项目"
    clone = tmp / "另存"
    win = MainWindow(Project.open(bench))
    win.show()
    QTest.qWait(350)
    # Pick paths deterministically; signals, handlers, validation and timers are the production ones.
    with patch.object(W.QFileDialog, "getExistingDirectory", return_value=str(project)):
        action(win, "new")
    assert win.project.root == project
    xml = bench / "robot/robot.xml"
    with patch.object(W.QFileDialog, "getOpenFileName", return_value=(str(xml), "")):
        action(win,"import_robot")
    win.select_node("joint", "shoulder")
    assert win.fields.numbers("axis", 3) == [0,0,1] and win.fields.numbers("ref",1) == [0]
    win.fields.widgets["range"].setText("-1.8 1.8")
    click(win, "applyProperties")
    assert win.session.joints()["shoulder"]["maximum"] == 1.8
    win.goal.setValue(-14)
    click(win, "sendGoal")
    action(win,"start")
    await_condition(lambda: win.session.clock > .6, "界面关节未运动")
    action(win,"pause")
    readback = win.session.joints()["shoulder"]["value"]
    assert abs(readback-math.radians(-14)) < .02
    paused = win.session.clock
    action(win, "step")
    assert abs(win.session.clock - paused - win.session.dt) < 1e-10
    action(win,"reset")
    win.overlays[0].click()
    QTest.qWait(100)
    assert not win._render_failed
    win.overlays[0].click()

    for filename in ("02_trajectory.py","03_push.py"):
        with patch.object(W.QFileDialog, "getOpenFileName", return_value=(str(bench/"scripts"/filename),"")):
            click(win, "importScript")
        assert win.scripts.currentText() == filename
        if filename.startswith("02"):
            trajectory = run_selected(win)
            assert any(abs(row["joints"]["shoulder"]["value"]) > .1 for row in trajectory if row["event"]=="sample")
    action(win,"reset")
    capture(win, "desktop-before.png")
    first = run_selected(win)
    initial = next(row["objects"]["cube"] for row in first if row["event"]=="sample")
    final = win.session.state()["objects"]["cube"]
    delta = math.dist(initial[:2], final[:2])
    assert delta > .01 and any({c["a"], c["b"]} == {"paddle", "cube"}
                               for row in first if row["event"]=="sample" for c in row["contacts"])
    capture(win, "desktop-after.png")
    shutil.copyfile(win.runner.last_record, ROOT/"evidence/desktop-push.jsonl")
    action(win,"stop")
    action(win,"reset")
    second = run_selected(win)
    other = win.session.state()["objects"]["cube"]
    assert math.dist(initial[:2], other[:2]) > .01
    # Abort a live worker doing unrelated Python work. A broken script must show a real traceback.
    busy = tmp/"busy.py"
    busy.write_text("print('WORKER_READY')\nwhile True:\n    pass\n", encoding="utf8")
    win.run_script(busy)
    await_condition(lambda: "WORKER_READY" in win.console.toPlainText(),"计算脚本未启动")
    begin = monotonic()
    click(win,"abortScript")
    stop_latency = monotonic() - begin
    assert not win.runner.active and stop_latency < 2
    bad = tmp/"fail_case.py"
    bad.write_text("raise RuntimeError('定位测试')\n", encoding="utf8")
    win.run_script(bad)
    await_condition(lambda: not win.runner.active, "异常脚本未结束")
    assert "fail_case.py" in win.console.toPlainText() and "line 1" in win.console.toPlainText()
    action(win, "reset")

    win.select_node("link","forearm")
    win.fields.widgets["pos"].setText("0.10 0 0")
    click(win, "applyProperties")
    changed = win.session.pose()["pos"]
    assert abs(changed[0]-.185)<.0001
    action(win,"save")
    with patch.object(W.QFileDialog, "getExistingDirectory", return_value=str(clone)):
        action(win,"save_as")
    assert win.project.root == clone
    win.close()
    win = MainWindow(Project.open(bench))
    win.show()
    with patch.object(W.QFileDialog, "getOpenFileName", return_value=(str(clone/"project.json"),"")):
        action(win,"open")
    assert win.session.joints()["shoulder"]["minimum"] == -1.8
    assert win.session.pose()["pos"] == changed
    assert len(win.project.data["scripts"]) == 2
    win.scripts.setCurrentText("03_push.py")
    run_selected(win)
    r2_copy = Project.open(ROOT/"examples/Arm500_R2").save_as(tmp/"R2 台架")
    with patch.object(W.QFileDialog, "getOpenFileName",
                      return_value=(str(r2_copy.root/"project.json"),"")):
        action(win,"open")
    assert "R2" in win.windowTitle()
    r2_joints = list(win.session.joints())
    win.scripts.setCurrentText("02_push.py")
    r2_rows = run_selected(win)
    r2_trace = [r for r in r2_rows if r["event"] == "sample"]
    r2_delta = math.dist(r2_trace[0]["objects"]["cube"][:2], r2_trace[-1]["objects"]["cube"][:2])
    assert r2_delta > .01
    assert any({c["a"],c["b"]} == {"left_pad","cube"} for r in r2_trace for c in r["contacts"])
    capture(win,"desktop-r2.png")
    win.close()
    return dict(qt_platform=app.platformName(), screen=app.primaryScreen().name(),
                manual_goal_deg=-14, manual_feedback_rad=readback, restored_limit_rad=[-1.8,1.8],
                changed_tip_m=changed, push_horizontal_m=delta,
                repeat_horizontal_m=math.dist(initial[:2],other[:2]), busy_abort_s=stop_latency,
                exception_located=True, reopened_scripts=2, r2_joints=r2_joints,
                r2_push_horizontal_m=r2_delta)


def main():
    app = W.QApplication([])
    app.setQuitOnLastWindowClosed(False)
    with TemporaryDirectory() as tmp:
        report = run(app, Path(tmp))
    text = json.dumps(report, indent=2, ensure_ascii=False)
    (ROOT/"evidence/desktop.json").write_text(text+"\n",encoding="utf8")
    print(text)


if __name__ == "__main__":
    main()
