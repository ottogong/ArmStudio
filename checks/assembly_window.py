"""从模型菜单进入，对两种真实装配逐件核对显示位移、归位、来源检索和主仿真隔离。"""
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

os.environ.setdefault("QT_SCALE_FACTOR","1.5")
import mujoco as mj
import numpy as np
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.project import Project
from studio.ui import MainWindow
from desktop import await_condition


def shot(window,name):
    QTest.qWait(70)
    assert window.grab().save(str(ROOT/f"evidence/assembly-{name}.png"))


def verify(host,name,query,parts):
    action=host.findChild(G.QAction,"action_assembly")
    assert action and action.property("commandGroup")=="模型"
    session=host.session
    e=session.engine
    q0=e.data.qpos.copy()
    ctrl=e.data.ctrl.copy()
    col=(e.model.geom_contype.copy(),e.model.geom_conaffinity.copy(),e.model.geom_group.copy())
    clock=session.clock
    center,size=e.framing()
    camera=(512,328,305,-30,max(size)*1.75,center)
    live_before=e.render(*camera).copy()
    manifest=sha256((host.project.root/"project.json").read_bytes()).hexdigest()
    action.trigger()
    win=host.workbenches["assembly"]
    win.resize(1010,650)
    win.show()
    win.activateWindow()
    v=win.viewer
    await_condition(lambda:not win.viewport.image.isNull(),"装配未绘制："+win.measure.text())
    assert not win.failed
    assert v.model is not e.model and v.data is not e.data
    assert np.array_equal(v.data.qpos,q0)
    known=sum(sum(members.values()) for _,members in v.mesh_info.values())
    assert known==parts
    source=q0.copy()
    def draw(): win.draw(); QTest.qWait(30); win.draw()
    def display_positions():
        scene=v._renderer.scene
        return {g.objid:g.pos.copy() for g in scene.geoms[:scene.ngeom] if g.objtype==mj.mjtObj.mjOBJ_GEOM}
    def scene_image():
        win.viewport.dirty=True
        draw()
        return v._renderer.render().copy()
    def error(pos):
        return max(np.linalg.norm(point-e.data.geom_xpos[g]) for g,point in pos.items())
    orig=display_positions()
    assert set(orig)==set(v.ids) and error(orig)<1e-6
    win.search.setText(query)
    QTest.keyClick(win.search,C.Qt.Key.Key_Return)
    ids=win.selected
    assert len(ids)==1 and not win.tree.currentItem().isHidden() and win.parts.count()>0,query
    item=win.tree.currentItem()
    assert any(query in win.parts.item(i).text() for i in range(win.parts.count()))
    win.search.clear()
    draw()
    highlighted=next(x for x in v._renderer.scene.geoms[:v._renderer.scene.ngeom]
                     if x.objtype==mj.mjtObj.mjOBJ_GEOM and x.objid==ids[0])
    np.testing.assert_allclose(highlighted.rgba,[1,.64,.13,1],atol=.0001)
    win.locate.click()
    assert np.allclose(win.viewport.center,v.framing(ids)[0])
    win.isolate.click()
    draw()
    assert set(display_positions())==set(ids)
    measured=None
    if name=="r2":
        shot(win,"r2-isolate")
        view=win.viewport
        tool=view.tools
        tool._populate()
        next(a for a in tool.menu.actions() if a.objectName()=="surfaceRuler").trigger()
        center,size=v.framing(ids)
        x,y,z=center
        surface_z=z-size[2]/2+.0008
        for angle,sign in ((180,1),(0,-1)):
            tool.move([angle,0.,.06,x,y,surface_z])
            QTest.qWait(340)
            draw()
            u,p=tool.frame.project([x+sign*size[0]/2,y,surface_z])
            QTest.mouseClick(view,C.Qt.MouseButton.LeftButton,pos=C.QPoint(round(u*view.width()),round(p*view.height())))
        assert len(tool.points)==2
        measured=float(np.linalg.norm(tool.frame.world(tool.points[0])-tool.frame.world(tool.points[1]))*1000)
        assert abs(measured-23)<.02,(measured,tool.text)
        tool.measure(False)
        view.azimuth,view.elevation=305.,-27.
    win.restore.click()
    item.setCheckState(1,C.Qt.CheckState.Unchecked)
    draw()
    assert ids[0] not in display_positions()
    item.setCheckState(1,C.Qt.CheckState.Checked)
    win.fit()
    before=scene_image()
    if name=="v1": shot(win,"v1")
    win.play.click()
    await_condition(lambda:5<win.slider.value()<90,"分解动画没有中间态")
    middle=win.slider.value()
    await_condition(lambda:win.slider.value()==100,"展开未到终点")
    draw()
    moved=display_positions()
    max_offset=max(float(np.linalg.norm(moved[g]-orig[g])) for g in orig)
    assert max_offset>.05 and error(moved)>.05
    for body,members in v.by_body.items():
        ref=members[0]
        for g in members:
            np.testing.assert_allclose(moved[g]-moved[ref],orig[g]-orig[ref],atol=1e-6)
    assert np.array_equal(v.data.geom_xpos,e.data.geom_xpos)
    win.level.setCurrentIndex(1)
    draw()
    moved_parts=display_positions()
    divergence=max(np.linalg.norm(moved_parts[g]-moved[g]) for g in v.ids)
    assert divergence>.015
    win.viewport.tools._populate()
    ruler=next(a for a in win.viewport.tools.menu.actions() if a.objectName()=="surfaceRuler")
    assert not ruler.isEnabled()
    expect=int(ids[0])
    frame=win.viewport.tools.frame
    # Use an actual rendered pixel on the chosen part to select via an exploded picking ray.
    ren=v._renderer
    ren.enable_segmentation_rendering()
    try: seg=ren.render()
    finally: ren.disable_segmentation_rendering()
    ys,xs=np.where((seg[:,:,0]==expect)&(seg[:,:,1]==mj.mjtObj.mjOBJ_GEOM))
    assert len(xs)>0,(query,len(xs))
    pick=len(xs)//2
    x,y=xs[pick],ys[pick]
    w,h=win.viewport.width(),win.viewport.height()
    where=C.QPoint(int((x+.5)*w/seg.shape[1]),int((y+.5)*h/seg.shape[0]))
    view=win.viewport
    win.tree.setCurrentItem(None)
    QTest.mouseClick(view,C.Qt.MouseButton.LeftButton,pos=where)
    assert win.selected==(expect,),(query,where,win.selected)
    # Mouse navigation still rotates, and neither picking nor orbiting updates live physics.
    az=view.azimuth
    QTest.mousePress(view,C.Qt.MouseButton.LeftButton,pos=C.QPoint(60,70))
    QTest.mouseMove(view,C.QPoint(123,80),20)
    QTest.mouseRelease(view,C.Qt.MouseButton.LeftButton,pos=C.QPoint(123,80))
    assert view.azimuth!=az
    view.azimuth,view.elevation=305.,-27.
    win.fit()
    draw()
    shot(win,name+"-exploded")
    win.play.click()
    await_condition(lambda:win.slider.value()==0,"合拢动画未到 0%")
    win.fit()
    after=scene_image()
    delta=abs(after.astype(float)-before.astype(float)).max()
    assert delta==0,(name,delta)
    restored=display_positions()
    assert error(restored)<1e-6
    win.viewport.tools._populate()
    ruler=next(a for a in win.viewport.tools.menu.actions() if a.objectName()=="surfaceRuler")
    assert ruler.isEnabled()
    # Verify live render, model collision filters, controls and on-disk manifest after the display operations.
    assert session.clock==clock and np.array_equal(source,e.data.qpos) and np.array_equal(ctrl,e.data.ctrl)
    for current,saved in zip((e.model.geom_contype,e.model.geom_conaffinity,e.model.geom_group),col):
        np.testing.assert_array_equal(current,saved)
    np.testing.assert_array_equal(live_before,e.render(*camera))
    assert manifest==sha256((host.project.root/"project.json").read_bytes()).hexdigest()
    if name=="r2":
        win.resize(540,510)
        QTest.qWait(60)
        assert win.sources_button.isVisible() and win.split.orientation()==C.Qt.Orientation.Vertical
        assert win.viewport.mapTo(win,win.viewport.rect().bottomRight()).y()<win.height()
        seen=[]
        def inspect():
            dialog=W.QApplication.activeModalWidget()
            if isinstance(dialog,W.QDialog):
                rows=dialog.findChild(W.QListWidget)
                seen.extend(rows.item(i).text() for i in range(rows.count()))
                dialog.accept()
            else: C.QTimer.singleShot(10,inspect)
        C.QTimer.singleShot(10,inspect)
        win.sources_button.click()
        assert query in seen
    return dict(bodies=len(v.by_body),visual_geometries=len(v.ids),cad_members=known,source_search=query,
                selected_mesh=v.geom_name(expect),animation_midpoint=middle,body_separation_max_mm=max_offset*1000,
                geometry_additional_offset_max_mm=float(divergence*1000),
                assembled_position_error_mm=error(restored)*1000,assembled_render_max_pixel_delta=delta,
                original_bounds_mm=(np.array(v.framing()[1])*1000).tolist(),
                surface_pcb_width_mm=measured,
                exploded_pixel_picked=True,untouched_live_model_state_manifest_and_render=True)


if __name__=="__main__":
    app=W.QApplication([])
    app.setQuitOnLastWindowClosed(False)
    with TemporaryDirectory() as scratch:
        tmp=Path(scratch)
        v1=Project.open(ROOT/"examples/V1_B125").save_as(tmp/"v1")
        r2=Project.open(ROOT/"examples/Arm500_R2").save_as(tmp/"r2")
        host=MainWindow(v1)
        host.show()
        result={"v1":verify(host,"v1","微张夹爪 左爪",170)}
        old=host.workbenches["assembly"]
        host.open_project(r2.root)
        assert old.viewer._renderer is None
        result["r2"]=verify(host,"r2","J1_MT6701_PCB",117)
        frozen=host.workbenches["assembly"]
        opened=frozen.viewer.data.qpos.copy()
        joint=host.session.joints()["J1"]["value"]
        host.session.set_target("J1",joint+.12)
        host.session.start()
        host.session.advance(60)
        host.session.pause()
        assert not np.array_equal(host.session.engine.data.qpos,opened)
        np.testing.assert_array_equal(frozen.viewer.data.qpos,opened)
        frozen.close()
        again=host.show_tool("assembly")
        np.testing.assert_array_equal(again.viewer.data.qpos,host.session.engine.data.qpos)
        result["r2"]["reopened_live_pose_at_s"]=again.viewer.stamp
        host.close()
    out=json.dumps(result,ensure_ascii=False,indent=2)
    (ROOT/"evidence/assembly-window.json").write_text(out+"\n",encoding="utf8")
    print(json.dumps(result,indent=2,ensure_ascii=True))
