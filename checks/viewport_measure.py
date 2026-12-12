"""通过两次不同的真实视图点击一只方块的正反面，核对冻结帧与随体尺寸。"""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from desktop import await_condition
from studio.project import Project
from studio.ui import MainWindow


def action(t, label):
    t._populate()
    next(act for act in t.menu.actions() if act.text()==label).trigger()
    await_condition(lambda:t.phase.state()==C.QAbstractAnimation.State.Stopped,"视角动画未结束")
    await_condition(lambda:not t.view.dirty,"视角结束后画面未刷新")


def click_world(view, xyz):
    u,v = view.tools.frame.project(xyz)
    assert 0 < u < 1 and 0 < v < 1
    QTest.mouseClick(view,C.Qt.MouseButton.LeftButton,pos=C.QPoint(round(u*view.width()),round(v*view.height())))


def exercise(folder):
    p = Project.open(ROOT/"examples/bench").save_as(folder/"project")
    cube = next(o for o in p.data["scene"] if o["kind"]=="block")
    cube["pos"] = [-.07,.10,.025]
    p.save()
    w = MainWindow(p)
    w.show()
    QTest.qWait(190)
    v,t = w.viewport,w.viewport.tools
    t.move([315.,-30.,.26,*cube["pos"]])
    QTest.qWait(330)
    action(t,"右视 YZ")
    action(t,"表面两点测距")
    assert t.measuring
    x,y,z = cube["pos"]
    click_world(v,[x+.025,y,z])
    assert len(t.points)==1 and t.points[0].geom_name==cube["name"],t.points
    action(t,"左视 YZ")
    click_world(v,[x-.025,y,z])
    assert len(t.points)==2 and t.points[1].geom_name==cube["name"],t.points
    measured = np.linalg.norm(t.frame.world(t.points[1])-t.frame.world(t.points[0]))*1000
    assert abs(measured-50)<.02,t.text
    action(t,"等轴视图")
    assert "50.0" in t.text
    assert v.grab().save(str(ROOT/"evidence/viewport-ruler.png"))
    before = json.dumps(w.session.state()["tip"])
    q_before = w.session.engine.data.qpos.copy()
    for _ in range(2):
        t.frame.hit(.4,.4)
    assert before == json.dumps(w.session.state()["tip"]) and np.array_equal(q_before,w.session.engine.data.qpos)
    # Advance a free body between render and click. The click must use the displayed frame.
    displayed = t.frame.world(t.points[0]).copy()
    last = t.frame.time
    w.session.engine.data.qvel[-6] = .16
    w.session.start()
    w.session.advance(22)
    w.session.pause()
    assert last != w.session.clock and np.array_equal(displayed,t.frame.world(t.points[0]))
    v.dirty = True
    w._display()
    shift = float(np.linalg.norm(t.frame.world(t.points[0])-displayed)*1000)
    assert shift > .1 and abs(np.linalg.norm(t.frame.world(t.points[1])-t.frame.world(t.points[0]))*1000-measured)<1e-9
    t.move([t.snapshot()[0]+60,*t.snapshot()[1:]])
    t.phase.setCurrentTime(90)
    chosen=t.snapshot()
    def enter_name(*args):
        QTest.qWait(390)
        assert t.snapshot()==chosen,"输入名称期间相机仍在转动"
        return "夹块斜视",True
    with patch.object(W.QInputDialog,"getText",side_effect=enter_name):
        action(t,"保存当前视角…")
    saved = t._views()["夹块斜视"]
    assert saved==t.snapshot()==chosen
    w.open_project(w.project.root)
    assert not t.points and not t.measuring and t._views()["夹块斜视"] == saved
    replay = w.show_tool("replay")
    replay.example.click()
    await_condition(lambda:replay.replay is not None and replay.viewport.tools.frame is not None,"回放未渲染")
    rt = replay.viewport.tools
    action(rt,"俯视 XY")
    action(rt,"表面两点测距")
    assert rt.measuring and rt.frame.hit(.5,.5) is not None and rt._views()["夹块斜视"] == saved
    w.close()
    return dict(cube_nominal_mm=50, measured_opposite_surfaces_mm=measured,
                anchored_displacement_mm=shift, pick_preserved_live_qpos=True,
                bookmarked_reopened=True, save_during_camera_move_frozen=True, replay_frame_pick=True)


if __name__=="__main__":
    app = W.QApplication([])
    with TemporaryDirectory(prefix="armstudio-ruler-") as path:
        report = exercise(Path(path))
    output = json.dumps(report,indent=2)
    (ROOT/"evidence/viewport-ruler.json").write_text(output+"\n",encoding="utf8")
    print(output)
