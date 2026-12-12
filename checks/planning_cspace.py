"""从避障规划原生窗口切换直线与绕行。在 V2 冻结现场独立核对每个构型。"""
import argparse
import json
from math import cos, dist, radians, sin
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

APP=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(APP))
from studio.example_workspace import copy_template
from studio.scene import make_object
from studio.v2_practice import detour_post


def fixture_copy(dest):
    return copy_template(APP/"examples/V2_J1_J2",dest,prepare=detour_post)


def verify_frames(live,frames):
    import mujoco as mj
    model=live.engine.model
    data=mj.MjData(model)
    worst=0.
    blocked=[]
    for i,row in enumerate(frames):
        a,b=row["q"]
        xyz=(.3*cos(a)+.25*cos(a+b),-.15+.3*sin(a)+.25*sin(a+b),.12)
        worst=max(worst,dist(xyz,row["xyz"]))
        for n,q in zip(("J1","J2"),(a,b)):
            data.qpos[model.joint(n).qposadr[0]]=q
        mj.mj_fwdPosition(model,data)
        pairs={tuple(sorted((model.geom(c.geom1).name,model.geom(c.geom2).name))) for c in data.contact if c.dist<=0}
        assert pairs=={tuple(message["pair"]) for message in row["contacts"]}
        assert row["blocked"]==bool(pairs)
        if pairs:
            assert ("forearm_rail","survey_post") in pairs
            blocked.append(i)
    assert worst<1e-10
    return dict(frames=len(frames),max_analytic_error_m=worst,blocked=len(blocked),
                first_hit=frames[blocked[0]] if blocked else None)


def edge_cases(folder):
    from studio.collision_planning import FrozenScene,plan
    from studio.control import Session
    from studio.workbench_planning import _configuration_route
    p=fixture_copy(folder/"单轴接触范围")
    with Session(p,render=False) as s:
        scene=FrozenScene(s,["J1","J2"])
        incomplete=plan(scene,p.data["planning_targets"],max_checks=3)
        assert incomplete.code=="budget" and incomplete.direct and not incomplete.straight_knots()
    post=make_object("upper_support","obstacle")
    post.update(pos=[.15*cos(radians(30)),-.15+.15*sin(radians(30)),.186],size=[.016,.016,.03])
    p.data["scene"].append(post)
    with Session(p,render=False) as s:
        scene=FrozenScene(s,["J2"])
        result=plan(scene,{"J2":radians(100)},search=False)
        assert result.code=="direct"
        both=FrozenScene(s,["J1","J2"])
        assert any(tuple(h["pair"])==("upper_rail","upper_support") for h in both.contacts(both.data))
        try:
            _configuration_route(scene,s,result.straight_knots())
        except ValueError as exc:
            assert "固定构件接触" in str(exc),exc
        else:
            raise AssertionError("固定上臂与立柱的接触被忽略，路线应拒绝转入双轴图")
    return dict(incomplete_direct_rejected=True,changed_collision_scope_rejected=True)


def exercise(folder,images):
    os.environ["ARMSTUDIO_SETTINGS_DIR"]=str(folder/"个人设置")
    os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
    from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
    from PySide6.QtTest import QTest
    from checks.desktop import await_condition as wait
    from studio.control import Session
    from studio.experiment_movie import _film_font
    from studio.ui import MainWindow
    app=W.QApplication.instance() or W.QApplication([])
    font=app.font()
    font.setFamily(_film_font(app))
    app.setFont(font)
    p=fixture_copy(folder/"试算中的 V2")
    host=MainWindow(p)
    host.resize(1220,720)
    host.show()
    host.workspace.select("observe")
    host.physics_timer.stop()
    session=host.session
    def simulation():
        d=session.engine.data
        return (session.clock,session.status,session.command_timestamp,d.qpos.tobytes(),d.qvel.tobytes(),
                d.ctrl.tobytes(),session.trajectory_active)
    def plan(window,search):
        (window.search_button if search else window.line_button).click()
        wait(lambda:window.worker is None,"试算未结束",20)
        assert window.result is not None,window.detail.text()
        return window.result
    def screenshot(prefix):
        if images:
            QTest.qWait(80)
            host._display()
            assert not host._render_failed and host.grab().save(str(images/(prefix+".png")))
    try:
        host.findChild(G.QAction,"action_planning").trigger()
        w=host.workbenches["planning"]
        old=simulation()
        blocked_result=plan(w,False)
        assert blocked_result.code=="blocked" and not w.detour_chart.isEnabled() and w.cspace_button.isEnabled()
        w.cspace_button.click()
        dock=host.configuration_dock
        assert w.isMinimized() and dock.isVisible() and dock.label=="原关节直线" and dock.first_blocked is not None
        witness=blocked_result.hits[0]
        assert any(dist(f["q"],witness["q"])<1e-14 and f["blocked"] for f in dock.line)
        direct=verify_frames(session,dock.line)
        assert direct["blocked"] and direct["blocked"]<direct["frames"]
        dock.map_btn.click()
        wait(lambda:dock.future is None,"构型碰撞图未完成",20)
        blocked_grid=sum(cell>0 for row in dock.grid["values"] for cell in row)
        assert dock.grid["complete"] and 0<blocked_grid<dock.grid["checked"]
        dock.hit_action.trigger()
        assert dock.frame["blocked"] and dock.overlay()
        screenshot("planning-cspace-direct")
        assert host.show_tool("planning") is w and w.result is blocked_result
        result=plan(w,True)
        assert result.code=="detour" and w.detour_chart.isEnabled()
        # Both the main path and the direct alternative stay legible on pale tabletop geometry.
        picture=w.plot.grab().toImage().convertToFormat(G.QImage.Format.Format_RGB32)
        import numpy as np
        pixels=np.frombuffer(picture.constBits(),dtype=np.uint32,count=picture.sizeInBytes()//4)
        painted={color:int(np.count_nonzero(pixels==G.QColor(color).rgb()))
                 for color in (w.plot.PAPER,w.plot.PLANNED,w.plot.DIRECT,w.plot.HIT)}
        assert all(value>8 for value in painted.values()),painted
        if images:
            assert w.grab().save(str(images/"planning-world-routes.png"))
        endpoints=result.points[0],result.points[-1]
        w.cspace_button.click()
        assert dock.label=="规划绕行" and dock.first_blocked is None
        assert list(dock.knots)==[tuple(row[n] for n in dock.names) for row in result.points]
        detour=verify_frames(session,dock.line)
        assert not detour["blocked"]
        for q in dock.knots:
            assert any(dist(frame["q"],q)<1e-14 for frame in dock.line)
        dock.slider.setValue(len(dock.line)//2)
        assert dist(dock.frame["xyz"],session.engine.forward(dict(zip(dock.names,dock.frame["q"])))["pos"])<1e-10
        screenshot("planning-cspace-detour")
        assert host.show_tool("planning") is w and w.result is result
        w.direct_chart.trigger()
        assert dock.label=="原关节直线" and dock.first_blocked is not None
        assert list(dock.knots)[::len(dock.knots)-1]==[tuple(p[n] for n in dock.names) for p in endpoints]
        host.show_tool("planning")
        w.detour_chart.trigger()
        assert dock.label=="规划绕行" and dock.first_blocked is None and simulation()==old
        # Change actual joint feedback. Old UI results remain legible but may not be transferred.
        session.set_target("J1",.32)
        session.wait(.25)
        last=dock.line
        host.show_tool("planning")
        w.direct_chart.trigger()
        assert "重新试算" in w.detail.text() and dock.line is last and dock.label=="规划绕行"
        stale=w.detail.text()
        session.reset()
        w.direct_chart.trigger()
        assert "重新试算" in w.detail.text() and dock.line is last

        # A one-axis trial is representable when the other chart axis stays at its frozen start.
        w.table.item(1,0).setCheckState(C.Qt.Unchecked)
        assert plan(w,False).code in ("blocked","direct")
        w.cspace_button.click()
        assert dock.label=="原关节直线" and len({r["q"][1] for r in dock.line})==1
        host.show_tool("planning")
        session.step()
        assert not w.scene.stale(session),"静止裸臂在一个物理步内改变了几何或速度"
        last=dock.line
        w.cspace_button.click()
        assert "时钟" in w.detail.text() and dock.line is last

        # A different personal project has an additional wrist and moving jaw.
        r2=copy_template(APP/"examples/Arm500_R2",folder/"另一个 R2")
        host._switch(r2,Session(r2))
        w2=host.show_tool("planning")
        wait(lambda:w2.bound is host.session,"新工程没有绑定")
        w2.show_configuration(False)
        assert w2.result is None and not w2.cspace_button.isEnabled() and "重新试算" in w2.detail.text()
        for i in range(w2.table.rowCount()):
            n=w2.table.item(i,0).text()
            if n=="J3":
                value=w2.table.cellWidget(i,2)
                value.setValue(value.value()+8.)
        r=plan(w2,False)
        w2.cspace_button.click()
        assert "J3" in w2.detail.text() and "无法完整表示" in w2.detail.text(),(r.code,w2.detail.text())
        return dict(platform=app.platformName(),source_project="V2_J1_J2",payload_kg=0,axes=["J1","J2"],
                    direct=direct,planner_witness=witness,detour=detour,search_checks=result.checks,
                    grid_blocked=blocked_grid,world_plot_color_pixel_counts=painted,
                    planner_knots_rad=result.points,live_never_advanced_or_commanded=True,stale_reason=stale,
                    project_change_rejected=True,held_second_axis_supported=True,changing_third_axis_rejected=True,
                    returned_from_chart_without_new_search=True,advanced_clock_rejected=True,**edge_cases(folder))
    finally:
        host.close()


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture",type=Path,help="生成可打开的个人 V2 障碍工程")
    parser.add_argument("--report",type=Path)
    parser.add_argument("--images",type=Path,help="可选保存世界轨迹和构型空间的实际窗口截图")
    args=parser.parse_args()
    if args.fixture:
        print(fixture_copy(args.fixture).root/"project.json")
    else:
        if args.images:
            args.images.mkdir(parents=True,exist_ok=True)
        with TemporaryDirectory(prefix="arm-plan-cspace-") as tmp:
            report=exercise(Path(tmp),args.images)
        out=json.dumps(report,ensure_ascii=False,indent=2)
        if args.report:
            args.report.write_text(out+"\n",encoding="utf8")
        print(out)
