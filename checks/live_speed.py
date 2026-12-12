"""真实 Qt 定时器在四个现场倍率推进同一个 2 s 轨迹，比较每个固定物理步的状态。"""
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
import sys

os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
os.environ.setdefault("QT_SCALE_FACTOR","1.5")
import numpy as np
from PySide6 import QtCore as C,QtGui as G,QtWidgets as W
from PySide6.QtTest import QTest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.control import Session
from studio.gamepad_exchange import AXES,Publisher
from studio.project import Project
from studio.ui import MainWindow

POINTS=[(.45,{"shoulder":.21,"elbow":-.32}),(1.35,{"shoulder":-.16,"elbow":.27}),
        (2.,{"shoulder":.10,"elbow":-.10})]


def wait(pred,limit=25):
    end=monotonic()+limit
    while not pred():
        if monotonic()>end:
            raise AssertionError("等待 Qt 状态超时")
        QTest.qWait(6)


def state(s):
    data=s.engine.data
    return np.concatenate((data.qpos,data.qvel,data.ctrl))


def check(tmp):
    p=Project.open(ROOT/"examples/bench").save_as(tmp/"倍率试验")
    with Session(p) as reference:
        count=round(2/reference.dt)
        reference.schedule(POINTS)
        expected=[]
        for _ in range(count):
            reference.step()
            expected.append(state(reference))
        expected=np.array(expected)
    host=MainWindow(p)
    host.resize(475,395)
    host.show();host.activateWindow()
    QTest.qWait(180)
    sim=host.session
    capture=[]
    start=monotonic()
    times=[]
    measuring=False
    original=sim.step
    def step():
        original()
        if measuring and len(capture)<count:
            capture.append(state(sim))
            if len(capture)==count:
                times.append(monotonic()-start)
    sim.step=step
    def act(name):
        a=host.findChild(G.QAction,"action_"+name)
        assert a and a.isEnabled(),name
        a.trigger()
    ctrl=host.findChild(W.QToolButton,"liveSpeedControl")
    assert ctrl.isVisible() and host.rect().contains(ctrl.mapTo(host,ctrl.rect().center()))
    stop=next(w for w in host.transport_buttons if w.defaultAction().objectName()=="action_stop")
    assert stop.isVisible() and host.rect().contains(stop.mapTo(host,stop.rect().center()))
    # Use the global command palette through key events to select the actual QAction.
    ctrl.setFocus();QTest.keyClick(ctrl,C.Qt.Key.Key_K,C.Qt.KeyboardModifier.ControlModifier)
    wait(lambda:host.workspace.finder is not None)
    finder=host.workspace.finder
    QTest.keyClicks(finder.query,"speed 50");QTest.keyClick(finder.query,C.Qt.Key.Key_Return)
    wait(lambda:host.live_speed==.5)
    QTest.qWait(90)
    assert not host.runner.active and sim.clock==0
    # Open the actual split-button menu, then choose a rate by keyboard.
    def first_rate():
        if not host.speed_menu.isVisible():
            C.QTimer.singleShot(10,first_rate);return
        if host.speed_menu.activeAction() is not host.speed_menu.actions()[0]:
            for _ in range(5):
                QTest.keyClick(host.speed_menu,C.Qt.Key.Key_Down)
                if host.speed_menu.activeAction() is host.speed_menu.actions()[0]:
                    break
        QTest.keyClick(host.speed_menu,C.Qt.Key.Key_Return)
    C.QTimer.singleShot(20,first_rate)
    opt=W.QStyleOptionToolButton()
    ctrl.initStyleOption(opt)
    arrow=ctrl.style().subControlRect(W.QStyle.ComplexControl.CC_ToolButton,opt,
                                     W.QStyle.SubControl.SC_ToolButtonMenu,ctrl)
    QTest.mouseClick(ctrl,C.Qt.MouseButton.LeftButton,pos=arrow.center())
    wait(lambda:host.live_speed==.25,2)
    rates=[]
    for speed in (.25,.5,1.,2.):
        act("reset");act("speed_"+str(round(speed*100)))
        assert abs(sim.clock)<1e-9
        capture=[];times=[];measuring=True
        sim.schedule(POINTS)
        act("start");start=monotonic()
        wait(lambda:bool(times))
        observed=host.actual_speed
        host._readouts(sim.state())
        assert observed is not None and "实速" in host.clock_text.text()
        if speed==.5:
            assert host.grab().save(str(ROOT/"evidence/live-speed.png"))
        act("pause");measuring=False
        assert np.array_equal(expected,np.array(capture)),speed
        wall=times[0]; achieved=2/wall
        assert .83*speed<achieved<1.16*speed,(speed,wall,achieved,observed)
        assert abs(observed-speed)<.3*speed,(speed,observed)
        clock=sim.clock
        QTest.qWait(70)
        assert sim.clock==clock and host.actual_speed is None
        act("step")
        assert abs(sim.clock-clock-sim.dt)<1e-9
        rates.append(dict(selected=speed,wall_s=round(wall,4),achieved=round(achieved,4),displayed=round(observed,3)))
    act("reset");act("speed_50");sim.schedule(POINTS);act("start")
    wait(lambda:sim.clock>=.08)
    before_change=sim.clock
    act("speed_200")
    assert sim.clock>=before_change and sim.trajectory_active and sim.status=="running"
    wait(lambda:sim.clock>=.35)
    act("pause")
    # Enlarging the actual Qt timer interval deliberately misses the existing 80 ms catch-up ceiling.
    host.physics_timer.setInterval(210)
    act("reset");act("start")
    wait(lambda:host.actual_speed is not None,5)
    limited=host.actual_speed
    assert 0<limited<1.25 and host.live_speed==2
    host._readouts(sim.state())
    assert "实速" in host.clock_text.text()
    act("pause");host.physics_timer.setInterval(10)
    # Command-clock F5 runs with the same whole-step trace at both live selections.
    script=p.root/"scripts/指令试验.py"
    script.write_text('arm.set_target("elbow",-.18)\narm.wait(.161)\n'
                      'arm.trajectory([(.087,{"elbow":.12})])\narm.wait(.193)\n',encoding="utf8")
    host.script_clock.setChecked(True)
    command=[]
    for speed in (.25,2.):
        act("reset");act("speed_"+str(round(100*speed)))
        host.run_script(script)
        wait(lambda:host.runner.until is not None)
        assert host.runner.command_clock and host.actual_speed is None
        host._readouts(sim.state())
        assert "指令时钟" in host.clock_text.text()
        wait(lambda:not host.runner.active)
        command.append((sim.clock,state(sim)))
    assert .44<command[0][0]<.45 and command[0][0]==command[1][0] and np.array_equal(command[0][1],command[1][1])
    # Heartbeat uses a host monotonic timestamp independent of the selected physics pace.
    pad=host.show_tool("gamepad")
    source=p.root/"input/live-speed-snapshot.json"
    source.parent.mkdir(exist_ok=True)
    pad.source.setCurrentIndex(pad.source.findData("snapshot"))
    pad.set_input_file(source)
    publisher=Publisher(source)
    deadman=[]
    for speed in (.25,2.):
        act("reset");act("speed_"+str(round(100*speed)))
        neutral={a:0. for a in AXES}
        publisher.publish(neutral,False)
        pad.arm();assert pad.jog.phase=="ready"
        t0=monotonic();s0=sim.clock
        publisher.publish(dict(neutral,LX=.7),True)
        wait(lambda:pad.jog.phase=="active",1)
        wait(lambda:pad.jog.phase=="off",1)
        elapsed=monotonic()-t0
        assert .23<elapsed<.53 and "过期" in pad.status.text(),(elapsed,pad.status.text())
        deadman.append(dict(selected=speed,wall_s=round(elapsed,4),sim_delta_s=round(sim.clock-s0,4)))
    assert deadman[1]["sim_delta_s"]>4*deadman[0]["sim_delta_s"]
    assert host.close()
    return dict(qt_platform=W.QApplication.platformName(),scale_factor=host.devicePixelRatioF(),logical_width=475,
                timer="Qt PreciseTimer 10 ms",sim_duration_s=2.,step_s=sim.dt,steps=count,
                equal_every_qpos_qvel_ctrl=True,changing_rate_kept_live_trajectory=True,
                trajectory_sha256=sha256(expected.tobytes()).hexdigest(),
                rates=rates,paused_step_advances_one=True,rate_2x_under_210ms_timer=round(limited,4),
                deterministic_script_time_s=round(command[0][0],6),equal_command_clock_state=True,
                gamepad_stale_uses_wall_time=deadman)


if __name__=="__main__":
    app=W.QApplication([])
    app.setQuitOnLastWindowClosed(False)
    if app.platformName()=="offscreen" and os.name=="nt":
        font=G.QFontDatabase.addApplicationFont(str(Path(os.environ["WINDIR"])/"Fonts/msyh.ttc"))
        app.setFont(G.QFont(G.QFontDatabase.applicationFontFamilies(font)[0],10))
    with TemporaryDirectory() as temp:
        results=check(Path(temp))
    (ROOT/"evidence/live-speed.json").write_text(json.dumps(results,ensure_ascii=False,indent=2)+"\n","utf8")
    print(json.dumps(results,ensure_ascii=True,indent=2))
