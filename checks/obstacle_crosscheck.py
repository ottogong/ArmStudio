"""从真实 Qt 拖动、构型路线切换、存路点、试走与屏幕摇杆交叉核对障碍提示。"""
import argparse
import json
from math import cos, radians, sin
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from checks.desktop import await_condition
from studio.arm_guidance import COLORS, predict
from studio.configuration_space import ConfigurationSpace
from studio.example_workspace import copy_template
from studio.experiment_movie import _film_font
from studio.planar_motion import DragScene
from studio.ui import MainWindow
from studio.v2_practice import add_post
from studio.waypoints import Plan

LEFT=C.Qt.MouseButton.LeftButton


def display(host):
    W.QApplication.processEvents()
    host.viewport.dirty=True
    host._display()
    assert not host._render_failed,host.console.toPlainText()


def live(host):
    s=host.session
    return (s.clock,s.command_timestamp,s.status,s.engine.data.qpos.tobytes(),s.engine.data.ctrl.tobytes())


def rendered_color(host,point,color):
    view=host.viewport
    image=view.image.convertToFormat(G.QImage.Format.Format_RGBA8888)
    rgb=np.frombuffer(image.constBits(),np.uint8).reshape(image.height(),image.width(),4)[:,:,:3]
    u,v=view.tools.frame.project(point)
    x,y=round(u*image.width()),round(v*image.height())
    patch=rgb[max(0,y-13):y+14,max(0,x-13):x+14].astype(int)
    expected=G.QColor(color).getRgb()[:3]
    count=int(np.count_nonzero(np.max(abs(patch-expected),axis=2)<22))
    assert count>=3,(x,y,color,count)
    return count


def click_drag(host,point):
    tip,view=host.tip_drag,host.viewport
    def screen(p):
        x,y=view.tools.frame.project(p)
        px=C.QPoint(round(x*view.width()),round(y*view.height()))
        assert view.rect().contains(px)
        return px
    display(host)
    start,end=screen(host.session.pose()["pos"]),screen(point)
    QTest.mousePress(view,LEFT,pos=start)
    assert tip.dragging
    for n in range(1,6):
        QTest.mouseMove(view,start+(end-start)*n/5)
    QTest.mouseRelease(view,LEFT,pos=end)
    display(host)
    assert not tip.dragging and tip.preview
    return tip.preview


def check_elbow(host):
    tip,s=host.tip_drag,host.session
    tip.fit_reach()
    baseline=live(host)
    p=click_drag(host,tip.arm.point(np.radians([-35,100])))
    assert p.valid and "另一肘形" in p.message and "corner" in p.message,p.message
    space=ConfigurationSpace.from_session(s)
    solutions,_=tip.arm.solutions(p.point,space.start)
    assert len(solutions)==2 and all(not space.point(q)["blocked"] for q in solutions)
    routes=[space.line(space.start,q,201)["samples"] for q in solutions]
    counts=[sum(r["blocked"] for r in path) for path in routes]
    assert counts[0]>0 and counts[1]==0
    assert np.allclose(list(p.targets.values()),solutions[1])
    assert p.message==host.view_help.text() and "#176435" in host.view_help.styleSheet()
    painted=rendered_color(host,p.point,COLORS[p.status])
    tip.duration.setValue(3.2)
    QTest.mouseClick(tip.test,LEFT)
    await_condition(lambda:tip.trial.future is None,"教学臂试走未完成")
    assert tip.trial.result.ok and live(host)==baseline,tip.trial.summary.toolTip()
    summary=tip.trial.summary.toolTip()
    tip.trial.leave.click()
    QTest.mouseClick(tip.save,LEFT)
    table=host.workbenches["waypoints"]
    saved=table.plan().points[-1][1]
    assert np.allclose(list(saved.values()),solutions[1]) and live(host)==baseline
    assert table.save_path(s.project.root/"motions/branch.waypoints.json"),table.status.text()
    return dict(endpoint_mm=(p.point*1000).tolist(),joint_names=space.names,
                angle_solutions_deg=np.degrees(solutions).tolist(),endpoints_clear=True,
                blocked_out_of_201=counts,preview=p.message,color=COLORS[p.status],target_pixels=painted,
                saved_deg={n:np.degrees(v) for n,v in saved.items()},trial=summary)


def check_thin(host,folder,image):
    d=host.show_tool("cspace")
    display(host)
    s,tip=host.session,host.tip_drag
    baseline=live(host)
    sp=d.snapshot()
    target=(radians(35),sp.start[1])
    point=tip.arm.point(target)
    density={}
    for count in (7,8,19,81,161,501):
        rows=sp.line(sp.start,target,count)["samples"]
        density[str(count)]=[i+1 for i,p in enumerate(rows) if p["blocked"]]
        assert not rows[0]["blocked"] and not rows[-1]["blocked"]
    assert density["19"]==[] and density["81"]==[40] and len(density["161"])==3
    assert DragScene(s,tip.arm).preview(point).valid
    d.show_segments(sp,[sp.start,target],"窄立柱 · 单关节扫描")
    d.hit_action.trigger()
    assert d.slider.value()==39 and "thin_pin" in d.message.text()
    d.slider.setValue(80)
    pair=d.comparison
    pair.start_action.trigger()
    await_condition(lambda:pair.future is None,"两条路线未完成")
    messages=[]
    for expected in ("joint","cartesian","joint"):
        if pair.selected!=expected:
            pair.swap_action.trigger()
        assert pair.selected==expected and not d.frame["blocked"]
        QTest.mouseClick(d.store_btn,LEFT)
        message=host.statusBar().currentMessage()
        assert "已有受阻采样" in message and "thin_pin" in message and "waypoints" not in host.workbenches,message
        messages.append(message)
    pair.clear()
    coarse=d.snapshot()
    coarse_frames=coarse.line(coarse.start,target,19)["samples"]
    d.use_frames(coarse,[coarse.start,target],"19 个样本",19,coarse_frames,s.clock,s.command_timestamp)
    assert d.first_blocked is None and len(d.between)==1 and "已复核受阻构型" in d.message.text()
    tip.stage_point(point)
    display(host)
    p=tip.preview
    assert p.status=="blocked" and set(p.contact["pair"])=={"elbow_socket","thin_pin"}
    assert "#ad231c" in host.view_help.styleSheet() and not any(b.isEnabled() for b in (tip.test,tip.go,tip.save))
    painted=rendered_color(host,p.contact["pos"],COLORS[p.status])
    if image:
        assert host.grab().save(str(image))
    for b in (tip.test,tip.go,tip.save):
        QTest.mouseClick(b,LEFT)
    assert not tip.trial.active and "waypoints" not in host.workbenches and live(host)==baseline
    tip.clear()
    # Other joint path with both axes moving has no overlap with the retained J1-only hit.
    clear=(radians(26),radians(88))
    tip.stage_point(tip.arm.point(clear))
    assert tip.preview.valid and live(host)==baseline
    tip.clear()
    # A pre-existing plan can still be rehearsed in a fork to observe the actual contact.
    table=host.show_tool("waypoints",draft=True)
    path=s.project.root/"motions/既有路径.waypoints.json"
    Plan(s.waypoint_model(),[(1.,dict(zip(sp.names,target)))]).save(path)
    assert table.open_path(path)
    QTest.mouseClick(tip.strip.run,LEFT)
    await_condition(lambda:tip.trial.result is not None,"既有路径试走未完成")
    hit=tip.trial.result.first_hit
    assert hit and "thin_pin" in hit["pair"] and tip.trial.blocked and live(host)==baseline
    QTest.mouseClick(tip.trial.leave,LEFT)
    table.execute()
    assert not s.trajectory_active and "试走碰撞" in table.status.text()
    tip.clear()

    pad=host.show_tool("gamepad",dock=True)
    pad.start_button.click()
    assert pad.jog.phase=="ready",pad.status.text()
    center,r=pad.keyboard.geometry_for(0)
    end=(center+C.QPointF(r,0)).toPoint()
    QTest.mousePress(pad.keyboard,LEFT,pos=center.toPoint())
    QTest.mouseMove(pad.keyboard,end)
    s.advance(8)
    pad.poll()
    display(host)
    pad.local_feedback()
    prediction=predict(pad.jog,tip.arm,s.joints(),known=tip.known_contacts())
    assert prediction.contact and "thin_pin" in pad.forecast_hint.toolTip(),(prediction.warning(),pad.forecast_hint.toolTip())
    forward=prediction.warning()
    QTest.mouseMove(pad.keyboard,(center-C.QPointF(r,0)).toPoint())
    pad.poll()
    display(host)
    pad.local_feedback()
    assert not predict(pad.jog,tip.arm,s.joints(),known=tip.known_contacts()).contact
    QTest.mouseRelease(pad.keyboard,LEFT,pos=center.toPoint())
    pad.stop_button.click()
    display(host)
    assert pad.jog.phase=="off" and not pad.forecast_hint.text()
    # An edit before a rebinding can retain the angles as hints. Current collision geometry wins.
    gid=s.engine.model.geom("thin_pin").id
    body=s.engine.model.geom_bodyid[gid]
    s.engine.model.body_pos[body,0]+=.08
    tip.stage_point(point)
    assert tip.preview.valid,tip.preview.message
    tip.clear()
    # Ordinary project change invalidates the whole old scene, including its base.
    moved=copy_template(ROOT/"examples/V2_J1_J2",folder/"移动安装基座",
                        prepare=lambda p:p.data["base"].update(pos=[.08,.05,.1],euler=[.03,.09,.5]))
    assert host.open_project(moved.root/"project.json")
    tip.stage_point(tip.arm.point(target))
    assert tip.preview.valid and tip.known_contacts() is None
    return dict(post_size_mm=[.2,.2,2.],start_deg=np.degrees(sp.start).tolist(),end_deg=np.degrees(target).tolist(),
                blocked_sample_numbers_1_based=density,mode_switch=messages,preview=p.message,
                red=COLORS[p.status],contact_pixels=painted,disjoint_route_clear=True,screen_joystick=forward,
                retained_between_coarse_samples=True,existing_plan_trial_contact_s=hit["time"],
                reverse_and_release_clear=True,moved_post_clear=True,new_base_clear=True)


def run(folder,image):
    os.environ["ARMSTUDIO_SETTINGS_DIR"]=str(folder/"用户设置")
    os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
    app=W.QApplication.instance() or W.QApplication([])
    font=app.font()
    font.setFamily(_film_font(app))
    app.setFont(font)
    def elbow(p):
        p.data["scene"]=[o for o in p.data["scene"] if o["kind"]=="table"]
        a=radians(-18)
        add_post(p,"corner",(.088*cos(a),.088*sin(a),.081),(.002,.002,.001))
    def narrow(p):
        add_post(p,"thin_pin",(.28813457,.00089181,.176),(.0002,.0002,.002))
    bench=copy_template(ROOT/"examples/bench",folder/"双肘形",prepare=elbow)
    v2=copy_template(ROOT/"examples/V2_J1_J2",folder/"窄立柱",prepare=narrow)
    host=MainWindow(bench)
    host.show()
    host.resize(1210,780)
    host.display_timer.stop()
    host.physics_timer.stop()
    try:
        report=dict(platform=app.platformName(),hardware=False,bench=check_elbow(host))
        assert host.open_project(v2.root/"project.json")
        host.physics_timer.stop()
        report["v2"]=check_thin(host,folder,image)
        return report
    finally:
        with patch.object(W.QMessageBox,"question",return_value=W.QMessageBox.Discard):
            assert host.close()


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report",type=Path)
    parser.add_argument("--image",type=Path)
    args=parser.parse_args()
    with TemporaryDirectory(prefix="ArmStudio 障碍交叉复验 ") as tmp:
        report=run(Path(tmp),args.image)
    if args.report:
        args.report.write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n","utf8")
    print(json.dumps(report,ensure_ascii=True))
