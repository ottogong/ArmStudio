"""Visible goal picking, dragging in two planes, frozen offsets, IK status and ordinary execution."""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic,sleep

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.project import Project
from studio.control import Session
from studio.ui import MainWindow


def wait(test,note):
    t=monotonic()
    while not test():
        if monotonic()-t>30:raise AssertionError(note)
        QTest.qWait(10)
        sleep(.001)


def run(folder):
    bench=Project.open(ROOT/"examples/bench").save_as(folder/"bench")
    host=MainWindow(bench)
    host.show()
    host.findChild(G.QAction,"action_planning").trigger()
    w=host.workbenches["planning"]
    w.mode.setCurrentIndex(1)
    w.get_tip.click()
    assert [a.value() for a in w.xyz]==[175,0,25]
    assert w.plot.editable
    def direct():
        QTest.mouseClick(w.line_button,C.Qt.MouseButton.LeftButton)
        wait(lambda:w.worker is None,"逆解和路径检查超时")
        return w.result
    r=direct()
    assert r.ok and r.ik.residual<1e-12 and "仅位置" in w.cart_hint.text()
    w.view.setCurrentIndex(1)
    QTest.qWait(40)
    # In the XZ plane a drag changes X and Z but preserves the Y component.
    point=w.plot.rect().center()
    QTest.mousePress(w.plot,C.Qt.MouseButton.LeftButton,pos=point)
    QTest.mouseMove(w.plot,point+C.QPoint(-15,-27))
    QTest.mouseRelease(w.plot,C.Qt.MouseButton.LeftButton,pos=point+C.QPoint(-15,-27))
    assert w.xyz[1].value()==0 and w.xyz[2].value()!=25 and not w.execute.isEnabled()
    w.get_tip.click()
    w.xyz[2].setValue(45)
    assert direct().code=="unreachable" and "20.000 mm" in w.detail.text() and not w.execute.isEnabled()
    assert w.grab().save(str(ROOT/"evidence/tool-position-height.png"))
    w.mode.setCurrentIndex(2)
    w.object_box.setCurrentText("cube")
    for box,value in zip(w.xyz,[-35,-75,0]):box.setValue(value)
    assert direct().ok
    old=w.scene
    r2=Project.open(ROOT/"examples/Arm500_R2").save_as(folder/"r2")
    host._switch(r2,Session(r2))
    wait(lambda:w.bound is host.session,"切换模型后未重建目标")
    assert w.scene is None and old.stale(host.session) and w.object_box.currentText()=="cube"
    assert not w.execute.isEnabled() and [a.value() for a in w.xyz]==[0,0,0]
    w.view.setCurrentIndex(0)
    assert direct().code=="unreachable"
    w.xyz[2].setValue(-4)
    wall=direct()
    assert wall.code=="blocked" and "left_pad" in w.contacts.text()
    w.xyz[1].setValue(80)
    w.search_button.click()
    w.abort.click()
    wait(lambda:w.worker is None,"中止未返回")
    assert w.result.code=="cancelled"
    valid=direct()
    assert valid.ok and "J1、J2、J3" in w.cart_hint.text() and "70.00 / 215.00 / 21.00 mm" in w.cart_hint.text()
    assert w.grab().save(str(ROOT/"evidence/tool-position-r2.png"))
    w.execute.click()
    wait(lambda:w.execution is not None and w.execution.done,"R2 执行未结束")
    assert w.execution.tip_error_m<.0004 and "实际末端位置误差" in w.detail.text()
    data=dict(menu=True,take_tip=True,drag_XZ_holds_Y=True,fixed_height_failure=True,object_center_offset=True,
              new_model_clears_solution=True,blocked_pair=wall.hits[0]["contacts"][0]["pair"],
              cancelled=True,visible_IK_residual_mm=valid.ik.residual*1000,
              physical_steps=w.execution.steps,actual_tip_error_mm=w.execution.tip_error_m*1000)
    host.close()
    return data


if __name__=="__main__":
    app=W.QApplication([])
    app.setQuitOnLastWindowClosed(False)
    with TemporaryDirectory() as temp:
        report=run(Path(temp))
    data=json.dumps(report,ensure_ascii=False,indent=2)
    (ROOT/"evidence/tool-position-window.json").write_text(data+"\n",encoding="utf8")
    print(data)
