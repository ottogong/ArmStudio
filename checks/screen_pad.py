"""用真实 Qt 鼠标事件驱动一代 V1，检验回中、使能、示教和兼容的输入录像。"""
import json
from math import degrees
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
os.environ.setdefault("QT_SCALE_FACTOR","1.5")
from PySide6 import QtCore as C,QtGui as G,QtWidgets as W
from PySide6.QtTest import QTest

APP=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(APP))
from studio.gamepad_exchange import AXES
from studio.gamepad_tape import read_take
from studio.project import Project
from studio.ui import MainWindow


def exercise(temp):
    p=Project.open(APP/"examples/V1_B125").save_as(temp/"V1 鼠标")
    host=MainWindow(p)
    host.resize(690,485)
    host.show()
    host.physics_timer.stop()
    host.findChild(G.QAction,"action_gamepad").trigger()
    pad=host.workbenches["gamepad"]
    pad.resize(438,445)
    pad.raise_()
    pad.activateWindow()
    QTest.qWait(75)
    sim=host.session
    stick=pad.keyboard
    btn=C.Qt.MouseButton.LeftButton
    assert pad.source.currentData()=="sim" and "屏幕" in pad.source.currentText()
    assert pad.jog.phase=="off" and pad.width()<=455 and pad.height()<=470,(pad.size(),pad.minimumSizeHint())
    assert pad.rect().contains(pad.start_button.mapTo(pad,pad.start_button.rect().center()))
    center,r=stick.geometry_for(0)
    center=center.toPoint()
    def pos(x,y):
        return center+C.QPoint(round(r*x),round(-r*y))
    def press():
        QTest.mousePress(stick,btn,pos=center)
    def drag(x,y):
        QTest.mouseMove(stick,pos(x,y))
    def release(x=0,y=0):
        QTest.mouseRelease(stick,btn,pos=pos(x,y))
    def step(n):
        for _ in range(n):
            sim.advance(10)
            pad.poll()
    def targets():
        return {name:j["target"] for name,j in sim.joints().items()}
    assert {(b.axis,b.joint) for b in pad._bindings()}=={("LX","J1"),("LY","J2")}
    start=targets()
    press();drag(.67,-.48)
    assert stick.state().enable and stick.state().axes["LX"]>.5
    pad.poll()
    assert targets()==start and sim.clock==0 and not host.runner.active
    release()
    assert not stick.state().enable and not any(stick.state().axes.values())
    # Arming while dragging must wait for a real neutral sample.
    press();drag(.7,-.55)
    pad.arm()
    pad.frequency.stop()
    assert pad.jog.phase=="neutral"
    step(3)
    assert targets()==start
    release()
    pad.poll()
    assert pad.jog.phase=="ready"
    # A click outside the center or double-click cannot latch movement.
    QTest.mouseClick(stick,btn,pos=pos(.85,.2))
    QTest.mouseDClick(stick,btn,pos=center)
    QTest.mouseRelease(stick,btn,pos=center)
    step(2)
    assert not stick.state().enable and targets()==start
    sim.teach.start()
    pad.monitor_toggle.setChecked(True)
    pad.observer_timer.stop()
    for _ in range(3):
        QTest.qWait(20);pad.poll()
    tape=pad.monitor.tape
    tape.record.click()
    assert tape.recorder
    # Toggle the monitor off only after recording. All motion below is driven by genuine mouse input.
    press();drag(.72,-.62)
    state=stick.state()
    axes=[state.axes[a] for a in ("LX","LY")]
    assert abs(axes[0]-.72)<.04 and abs(axes[1]+.62)<.04,axes
    for _ in range(25):
        QTest.qWait(20);step(1)
    values={name:round(degrees(j["value"]),5) for name,j in sim.joints().items()}
    assert values["J1"]>degrees(start["J1"])+5 and values["J2"]<degrees(start["J2"])-4,(values,start)
    pad.local_feedback()
    assert "J1" in pad.live.text() and "J2" in pad.live.text()
    assert pad.grab().save(str(APP/"evidence/screen-pad-v1.png"))
    release(.72,-.62)
    assert not stick.state().enable and not any(stick.state().axes.values())
    frozen=targets()
    for _ in range(4):
        QTest.qWait(22);step(1)
    assert targets()==frozen and pad.jog.phase=="ready"
    tape.record.click()
    take=read_take(tape.last_path)
    assert take["source"]["kind"]=="screen" and take["axes"]==list(AXES)
    assert any(row[2] and row[1][0]>.6 for row in take["frames"])
    assert not take["frames"][-1][2] and not any(take["frames"][-1][1])
    (APP/"evidence/screen-pad.pad.json").write_bytes(tape.last_path.read_bytes())
    teach=sim.teach.last_record
    sim.teach.stop("完成鼠标摇杆演示")
    teach_rows=[json.loads(row) for row in teach.read_text("utf8").splitlines()]
    assert {r["joint"] for r in teach_rows if r.get("event")=="target"}=={"J1","J2"}
    pad.monitor_toggle.setChecked(False)
    # Dragging back to center while holding gives zero speed; focus loss also clears the deadman.
    press();drag(.65,.35);step(3);drag(0,0);step(2)
    at_center=targets();step(4)
    assert targets()==at_center and not pad.jog.moving and stick.state().enable
    drag(.62,.3);step(2)
    pad.stop_button.setFocus()
    assert not stick.state().enable and stick.drag is None
    settled=targets();step(4);assert targets()==settled
    release()
    pad.poll()
    press();drag(.75,.15);step(2)
    W.QApplication.sendEvent(stick,C.QEvent(C.QEvent.Type.UngrabMouse))
    assert not stick.state().enable and not pad.jog.moving
    release()
    pad.poll()
    # The prior keyboard workflow remains available with no mouse state mixed in.
    stick.setFocus()
    key=C.Qt.Key
    QTest.keyPress(stick,key.Key_Space);QTest.keyPress(stick,key.Key_D)
    step(3)
    assert stick.state().axes["LX"]==1. and pad.jog.phase=="active"
    QTest.keyRelease(stick,key.Key_D);QTest.keyRelease(stick,key.Key_Space)
    pad.poll();pad.poll()
    press();drag(-.6,.2);step(2)
    assert pad.jog.phase=="active" and pad.jog.moving
    W.QApplication.sendEvent(pad,C.QEvent(C.QEvent.Type.WindowDeactivate))
    assert pad.jog.phase=="off" and not stick.state().enable and not pad.jog.moving
    release()
    pad.source.setCurrentIndex(pad.source.findData("snapshot"))
    pad.arm()
    assert pad.jog.phase=="off" and not stick.isVisible()
    assert host.close()
    return dict(qt_platform=W.QApplication.platformName(),scale=pad.devicePixelRatioF(),
                pad_logical_size=[pad.width(),pad.height()],xinput_slots=pad.xinput.devices(),
                source="Qt 鼠标拖动屏幕左摇杆",axes_LX_LY=axes,actual_deg=values,
                initial_deg={name:round(degrees(v),5) for name,v in start.items()},
                preview_unarmed=True,held_at_arm_required_neutral=True,center_return_and_release_hold=True,
                click_outside_and_doubleclick_idle=True,focus_loss_and_mouse_ungrab_stop=True,
                window_deactivate_disarmed=True,disconnected_source_stopped=True,keyboard_still_works=True,
                teach_targets=sum(r.get("event")=="target" for r in teach_rows),tape_frames=len(take["frames"]))


if __name__=="__main__":
    app=W.QApplication([])
    app.setQuitOnLastWindowClosed(False)
    if app.platformName()=="offscreen" and os.name=="nt":
        f=G.QFontDatabase.addApplicationFont(str(Path(os.environ["WINDIR"])/"Fonts/msyh.ttc"))
        app.setFont(G.QFont(G.QFontDatabase.applicationFontFamilies(f)[0],10))
    with TemporaryDirectory() as d:
        report=exercise(Path(d))
    (APP/"evidence/screen-pad.json").write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n","utf8")
    print(json.dumps(report,ensure_ascii=True,indent=2))
