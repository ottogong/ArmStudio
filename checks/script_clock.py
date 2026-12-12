"""从编辑器运行同一脚本，对照不同刷新节奏和独立的同步 Session。"""
import argparse
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from desktop import await_condition
from studio.control import Session
from studio.project import Project
from studio.ui import MainWindow


SCRIPT = '''import json, time
def snapshot(label):
    state = arm.state()
    print(json.dumps([label, state["time"], state["joints"]["shoulder"]["value"], state["joints"]["shoulder"]["target"]]))

arm.reset()
snapshot("reset")
arm.set_target("shoulder", .23)
time.sleep(.081)
arm.wait(.031)
snapshot("wait")
arm.trajectory([(.037, {"shoulder": -.19}), (.111, {"shoulder": .13})])
time.sleep(.093)
snapshot("trajectory")
arm.wait(.103)
snapshot("settle")
'''


def run_window(host, editor, path, interval, fixed):
    host._transport("reset")
    host.physics_timer.setInterval(interval)
    action = host.findChild(G.QAction, "action_script_clock")
    if fixed:
        assert action, "脚本菜单缺少按指令推进选项"
    if action and action.isChecked() != fixed:
        action.trigger()
    editor.open_path(path)
    editor.activateWindow()
    editor.code.setFocus()
    QTest.keyClick(editor.code, C.Qt.Key.Key_F5)
    assert host.runner.active
    await_condition(lambda: not host.runner.active, "脚本未结束", 35)
    log = [json.loads(s) for s in host.runner.last_record.read_text(encoding="utf8").splitlines()]
    assert log[-1]["result"] == "脚本完成", log[-2:]
    data = host.session.engine.data
    return dict(checkpoints=[json.loads(v["text"]) for v in log if v["event"]=="output"],
                samples=[v["t"] for v in log if v["event"]=="sample"],
                qpos=data.qpos.tolist(), qvel=data.qvel.tolist(), ctrl=data.ctrl.tolist())


def reference(project):
    with Session(project) as sim:
        points = []
        def point(label):
            j = sim.joints()["shoulder"]
            points.append([label, sim.clock, j["value"], j["target"]])
        point("reset")
        sim.set_target("shoulder", .23)
        sim.wait(.031)
        point("wait")
        sim.trajectory([(.037, {"shoulder": -.19}), (.111, {"shoulder": .13})])
        point("trajectory")
        sim.wait(.103)
        point("settle")
        data = sim.engine.data
        return dict(checkpoints=points, qpos=data.qpos.tolist(), qvel=data.qvel.tolist(), ctrl=data.ctrl.tolist())


def transport_checks(host, editor, path):
    host._transport("reset")
    host.physics_timer.setInterval(10)
    script = path.with_name("暂停和自由运行.py")
    script.write_text('''import json, time
arm.wait(.42)
a = arm.state()["time"]
b = arm.state()["time"]
arm.start()
time.sleep(.35)
c = arm.state()["time"]
arm.pause()
time.sleep(.12)
d = arm.state()["time"]
print(json.dumps([a,b,c,d,arm.state()["time"]]))
''',encoding="utf8")
    editor.open_path(script)
    editor.run()
    await_condition(lambda:host.runner.until is not None and host.session.clock>.02, "未进入仿真等待")
    host._transport("pause")
    paused=host.session.clock
    QTest.qWait(90)
    assert host.session.clock==paused and host.runner.active
    host._transport("step")
    stepped=host.session.clock
    QTest.qWait(70)
    assert stepped==paused+host.session.dt and host.session.clock==stepped
    host._transport("start")
    await_condition(lambda:not host.runner.active,"脚本未在恢复后完成")
    rows=[json.loads(line) for line in host.runner.last_record.read_text(encoding="utf8").splitlines()]
    feedback=json.loads(next(row["text"] for row in rows if row["event"]=="output"))
    a,b,c,d,e=feedback
    assert abs(a-.42)<1e-10 and b==a+host.session.dt and c>b and d>=c and e==d, feedback
    script = path.with_name("终止计算.py")
    script.write_text('print("CLOCK-READY",flush=True)\nwhile True:\n    pass\n',encoding="utf8")
    editor.open_path(script)
    editor.run()
    await_condition(lambda:"CLOCK-READY" in editor.output.toPlainText(),"未进入子进程计算")
    start=host.session.clock
    QTest.qWait(100)
    assert host.session.clock==start
    host._transport("stop")
    assert not host.runner.active and host.session.clock==start
    return dict(paused_at=paused, manual_step=stepped, feedback=feedback, aborted_at=start)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--baseline-only", action="store_true")
    parser.add_argument("--report", type=Path)
    args=parser.parse_args()
    app=W.QApplication.instance() or W.QApplication([])
    with TemporaryDirectory() as directory:
        project=Project.open(ROOT/"examples/bench").save_as(Path(directory)/"时钟实验")
        path=project.root/"scripts"/"指令时钟.py"
        path.write_text(SCRIPT,encoding="utf8")
        host=MainWindow(project)
        host.show()
        editor=host.show_tool("editor")
        QTest.qWait(80)
        try:
            report={"dt":host.session.dt, "physics_timer_ms":[10,65], "reference":reference(project)}
            report["realtime"]=[run_window(host,editor,path,i,False) for i in report["physics_timer_ms"]]
            if not args.baseline_only:
                fixed=report["command_clock"]=[run_window(host,editor,path,i,True) for i in report["physics_timer_ms"]]
                assert fixed[0] == fixed[1], fixed
                for key, value in report["reference"].items():
                    assert fixed[0][key]==value, (key, fixed[0][key], value)
                report["transport"]=transport_checks(host,editor,path)
        finally:
            host.close()
    if args.report:
        args.report.write_text(json.dumps(report,indent=2,ensure_ascii=False)+"\n",encoding="utf8")
    for name in ("realtime","command_clock"):
        if name in report:
            print(name, [[row[1] for row in run["checkpoints"]] for run in report[name]])


if __name__=="__main__":
    main()
