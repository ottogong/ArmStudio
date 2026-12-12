"""在主窗口用鼠标拾取、平移和旋转，并独立读取已编译 MuJoCo 的实际几何。"""
import json
import os
from math import radians
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import numpy as np
os.environ.setdefault("QT_SCALE_FACTOR","1.5")
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.project import Project
from studio.scene import make_object
from studio.ui import MainWindow
from desktop import await_condition


def check(folder):
    p = Project.open(ROOT/"examples/bench").save_as(folder/"scene")
    obstacle = make_object("wall","obstacle")
    obstacle["pos"] = [-.105,-.04,.03]
    p.data["scene"].append(obstacle)
    cube = next(o for o in p.data["scene"] if o["name"]=="cube")
    cube["pos"] = [-.055,.05,.025]
    p.save()
    w = MainWindow(p)
    w.resize(1060,680)
    w.show()
    w.activateWindow()
    QTest.qWait(130)
    t,v = w.placement,w.viewport
    click = lambda widget: QTest.mouseClick(widget,C.Qt.MouseButton.LeftButton)
    def button(name):
        widget = w.findChild(W.QToolButton,name)
        assert widget and widget.isEnabled(),name
        click(widget)
    def orbit(az,el,center,dist=.47):
        v.tools.move([az,el,dist,*center])
        QTest.qWait(380)
        w._display()
    def pixel(xyz):
        uv = v.tools.frame.project(xyz)
        assert uv is not None and all(0<n<1 for n in uv),(xyz,uv)
        return C.QPoint(round(uv[0]*v.width()),round(uv[1]*v.height()))
    def surface(xyz):
        QTest.mouseClick(v,C.Qt.MouseButton.LeftButton,pos=pixel(xyz))
    def state(name):
        engine = w.session.engine
        idx = engine.model.geom(name).id
        return (engine.data.geom_xpos[idx].copy(),engine.data.geom_xmat[idx].reshape(3,3).copy(),
                2*engine.model.geom_size[idx].copy())
    def choose(name):
        t.selector.setCurrentIndex(t.selector.findData(name))
        assert t.name==name
    def capture(tag):
        QTest.qWait(65)
        assert w.grab().save(str(ROOT/f"evidence/placement-{tag}.png"))
    def manifest():
        return (w.project.root/"project.json").read_bytes()
    def stored(name):
        return next(o for o in Project.open(w.project.root).data["scene"] if o["name"]==name)
    # An unsaved form prevents this operation from replacing the current selection.
    field = w.fields.widgets["pos"]
    old = field.text()
    field.setText(old+" 99")
    button("placeScene")
    assert not t.active and field.text().endswith(" 99")
    field.setText(old)
    w.scripts.setCurrentIndex(1)
    editor = w.show_tool("editor")
    editor.code.appendPlainText("# 保留这行未保存草稿")
    chosen = editor.path
    pad = w.show_tool("gamepad")
    pad.deadzone.setValue(.21)
    w.activateWindow()
    w._transport("start")
    await_condition(lambda:w.session.clock>.04,"首次运行未推进")
    w._transport("pause")
    old_session = w.session
    before_clock = old_session.clock
    w.workspace.select("observe")
    button("placeScene")
    assert t.active
    orbit(90,-90,[.025,.034,0])
    surface([-.055,.05,.05])
    assert t.name=="cube" and tuple(w.selected)==("scene","cube")
    t.grid.setCurrentIndex(t.grid.findData(5))
    before = manifest()
    surface([-.0104,.0804,0])
    assert np.allclose(t.pose.pos,[-.01,.08,.025],atol=1e-12),t.pose
    assert w.session is old_session and w.session.clock==before_clock and manifest()==before
    button("turnPlus")
    assert abs(t.pose.euler[2]-radians(15))<1e-13
    capture("top")
    button("placementCancel")
    assert manifest()==before and np.allclose(t.pose.pos,[-.055,.05,.025])
    # Off-center press followed by drag must keep the grabbed offset; moving exactly along world XY.
    initial = pixel([-.043,.058,.05])
    # For the top perspective camera derive the world-plane displacement independently from the two ray points.
    end = pixel([-.015,.083,0])
    QTest.mousePress(v,C.Qt.MouseButton.LeftButton,pos=initial)
    QTest.mouseMove(v,end,30)
    QTest.mouseRelease(v,C.Qt.MouseButton.LeftButton,pos=end)
    dragged = t.pose.pos
    def horizontal(screen):
        f=v.tools.frame
        ray=f.ray(screen.x()/v.width(),screen.y()/v.height())
        return (f.eye-f.eye[2]/ray[2]*ray)[:2]
    expected_xy=np.round((np.array(cube["pos"][:2])+horizontal(end)-horizontal(initial))/.005)*.005
    np.testing.assert_allclose(dragged,(*expected_xy,.025),atol=1e-12)
    # Continue dragging the preview itself after it has left the original solid.
    ghost = pixel([dragged[0]+.016,dragged[1],.05])
    next_point = ghost+C.QPoint(23,8)
    QTest.mousePress(v,C.Qt.MouseButton.LeftButton,pos=ghost)
    QTest.mouseMove(v,next_point,20)
    QTest.mouseRelease(v,C.Qt.MouseButton.LeftButton,pos=next_point)
    expected_xy=np.round((np.array(dragged[:2])+horizontal(next_point)-horizontal(ghost))/.005)*.005
    np.testing.assert_allclose(t.pose.pos,(*expected_xy,.025),atol=1e-12)
    # Slanted camera: click through an object using the dedicated one-click destination control.
    orbit(301,-46,[.022,.04,.015],.51)
    button("placementDestination")
    surface([.0305,.0704,0])
    button("turnPlus")
    target = np.array([.03,.07,.025])
    assert np.allclose(t.pose.pos,target),t.pose
    capture("oblique")
    button("placementApply")
    pos,mat,dimensions = state("cube")
    np.testing.assert_allclose(pos,target,atol=1e-12)
    assert np.allclose(dimensions,[.05]*3) and np.isclose(np.arctan2(mat[1,0],mat[0,0]),radians(15))
    assert np.allclose(stored("cube")["pos"],target) and w.session.clock==0
    assert w.workbenches["editor"] is editor and editor.code.document().isModified()
    assert editor.path==chosen and w.scripts.currentData()==chosen.relative_to(w.project.root).as_posix()
    assert w.workbenches["gamepad"] is pad and pad.jog.session is w.session and pad.deadzone.value()==.21
    assert editor.code.toPlainText().endswith("未保存草稿")
    t.undo.trigger()
    assert np.allclose(state("cube")[0],cube["pos"]) and np.isclose(state("cube")[1][0,0],1)
    t.redo.trigger()
    assert np.allclose(state("cube")[0],target)
    w._display()
    # Static non-contact goal and static collision obstacle can both be selected by real pixels.
    orbit(90,-90,[.025,.034,0])
    for name in ("goal","wall"):
        c,rot,size = state(name)
        surface(c+rot[:,2]*size[2]/2)
        assert t.name==name,(t.name,name)
        button("turnMinus")
        button("placementApply")
        assert np.isclose(stored(name)["euler"][2],-radians(15))
        w._display()
    # Commit guards are re-checked after a preview, including scripts and recording.
    choose("cube")
    button("turnPlus")
    changed = manifest()
    w._transport("start")
    assert not t.active and not t.action.isEnabled() and manifest()==changed
    w._transport("pause")
    w._toggle_teach()
    assert w.session.teach.active and not t.action.isEnabled()
    w._toggle_teach()
    assert t.action.isEnabled()
    w.run_script(p.root/"scripts/01_joints.py")
    assert w.runner.active and not t.action.isEnabled()
    w._transport("stop")
    assert manifest()==changed
    assert editor.save()
    r2 = Project.open(ROOT/"examples/Arm500_R2").save_as(folder/"R2")
    w.open_project(r2.root)
    assert not t.undo.isEnabled() and not t.redo.isEnabled() and not t.active
    button("placeScene")
    orbit(90,-90,[.07,.135,.015],.57)
    surface([.07,.135,.05])
    assert t.name=="cube"
    button("placementDestination")
    surface([.084,.18,0])
    button("placementApply")
    r2_pos,_,r2_dim=state("cube")
    assert np.allclose(r2_pos,[.085,.18,.025]) and np.allclose(r2_dim,[.05]*3)
    w.resize(495,420)
    QTest.qWait(100)
    w._display()
    assert v.mapTo(w,v.rect().bottomLeft()).y()<t.bar.mapTo(w,t.bar.rect().topLeft()).y()
    for widget in (t.selector,t.grid,t.angle,t.destination,t.commit_btn,t.cancel_btn,t.info):
        end_point = widget.mapTo(w,widget.rect().bottomRight())
        assert w.rect().contains(end_point),(widget.objectName(),w.size(),end_point)
    capture("compact")
    compact=[w.width(),w.height(),w.devicePixelRatioF()]
    unchanged=manifest()
    replay = w.show_tool("replay")
    replay.load(ROOT/"assets/motion/r2-grip/transfer.jsonl")
    await_condition(lambda:replay.replay is not None and not replay.viewport.image.isNull(),"回放未加载")
    assert replay.findChild(W.QToolButton,"placeScene") is None and unchanged==manifest()
    replay.close()
    assert w.close()
    return dict(verified_projection=["俯视 XY","斜视 301° / −46°"], candidate_cancel_preserves_manifest=True,
                first_paused_clock_s=before_clock, preview_preserves_session_clock=True,
                actual_cube_mm=(pos*1000).tolist(), actual_dimensions_mm=(dimensions*1000).tolist(),
                actual_z_degrees=float(np.degrees(np.arctan2(mat[1,0],mat[0,0]))),
                real_pixel_drag_xy_mm=(np.array(dragged[:2])*1000).tolist(),
                goal_and_obstacle_selected_rotated=True,undo_redo_true_geometry=True,
                untouched_dirty_python_and_script_choice=True,dirty_form_retained=True,
                run_script_teach_prevent_writes=True, history_cleared_on_model_change=True,
                retained_gamepad_mapping=True,compact_logical_width_height_dpr=compact,
                draggable_preview=True, archive_view_remains_readonly=True,
                r2_actual_cube_mm=(r2_pos*1000).tolist())


if __name__=="__main__":
    app = W.QApplication([])
    app.setQuitOnLastWindowClosed(False)
    with TemporaryDirectory() as folder:
        result = check(Path(folder))
    report = json.dumps(result,indent=2,ensure_ascii=False)
    (ROOT/"evidence/scene-placement.json").write_text(report+"\n",encoding="utf8")
    print(json.dumps(result,indent=2,ensure_ascii=True))
