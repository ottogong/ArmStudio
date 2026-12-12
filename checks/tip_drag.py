"""从实窗拖动到关节路点与计划运动，外加独立 MuJoCo 正解对照。"""
import argparse
import json
from math import dist
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch
from time import perf_counter
import xml.etree.ElementTree as ET

import mujoco as mj
import numpy as np
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.control import Session
from studio.planar_motion import PlanarArm, DragScene
from studio.project import Project
from studio.scene import make_object
from studio.ui import MainWindow


def obstacle():
    wall = make_object("wall", "obstacle")
    wall.update(size=[.03,.03,.22], pos=[.145,-.005,.11])
    return wall


def geometry(folder):
    rng = np.random.default_rng(20261212)
    result = {}
    for name in ("bench", "V1_B125", "Arm500_R2", "V2_J1_J2", "V2_shifted", "V2_reversed"):
        custom = name in ("V2_shifted", "V2_reversed")
        p = Project.open(ROOT/"examples"/("V2_J1_J2" if custom else name))
        if custom:
            p = p.save_as(folder/name)
            p.data["base"].update(pos=[.05,-.1,.09],euler=[.04,-.12,.7])
            xml = p.root/p.data["robot"]
            tree = ET.parse(xml)
            tree.find(".//body[@name='forearm']").set("pos",".32 0 -.001")
            if name == "V2_reversed":
                tree.find(".//joint[@name='J2']").set("axis","0 0 -1")
            tree.write(xml,encoding="unicode")
        with Session(p) as s:
            a = PlanarArm(s.engine)
            data = mj.MjData(s.engine.model)
            if custom:
                assert abs(a.upper-.32)<1e-10 and abs(a.fore-.25)<1e-10
            poses = [a.reference,a.low,a.high,*(rng.uniform(a.low,a.high,(200,2)))]
            errors = []
            for q in poses:
                data.qpos[:] = s.engine.data.qpos
                data.qpos[a.addr] = q
                mj.mj_fwdPosition(s.engine.model,data)
                point = data.site_xpos[s.engine._tip].copy()
                candidates, reason = a.solutions(point,a.reference)
                assert candidates, (name,q,reason)
                for solution in candidates:
                    assert np.all(solution>=a.low) and np.all(solution<=a.high)
                    data.qpos[a.addr] = solution
                    mj.mj_fwdPosition(s.engine.model,data)
                    errors.append(dist(point,data.site_xpos[s.engine._tip]))
                errors.append(dist(point,a.point(q)))
            assert max(errors) < 2e-7
            assert not a.solutions(a.center+a.normal*.01,a.reference)[0]
            assert not a.solutions(a.center+a.x*(a.upper+a.fore+.01),a.reference)[0]
            result[name] = dict(samples=len(poses),max_fk_error_mm=max(errors)*1000,
                                lengths_mm=[a.upper*1000,a.fore*1000],sign=a.sign)
            if name=="V2_J1_J2":
                frozen = DragScene(s,a)
                before = s.engine.data.qpos.copy()
                timings=[]
                for q in poses[1:101]:
                    t=perf_counter()
                    preview = frozen.preview(a.point(q))
                    timings.append(1000*(perf_counter()-t))
                    assert preview.valid,preview
                assert np.array_equal(before,s.engine.data.qpos)
                assert frozen.preview(a.point(np.deg2rad([115,90]))).status=="near"
                assert "限位" in frozen.preview(a.point(np.deg2rad([128,90]))).message
                result[name].update(sample_p50_ms=float(np.median(timings)),
                                    sample_p95_ms=float(np.percentile(timings,95)))
    return result


def exercise(folder, images):
    p = Project.open(ROOT/"examples/V2_J1_J2").save_as(folder/"V2")
    h = MainWindow(p)
    h.physics_timer.stop()
    h.display_timer.stop()
    h.resize(1280,800)
    h.show()
    h.activateWindow()
    QTest.qWait(45)
    d,v = h.tip_drag,h.viewport
    left = C.Qt.MouseButton.LeftButton
    results = {}

    def refresh(name=""):
        W.QApplication.processEvents()
        h._display()
        assert not h._render_failed,h.console.toPlainText()
        if images and name:
            assert h.grab().save(str(images/(name+".png")))

    def screen(point):
        x,y = v.tools.frame.project(point)
        pos = C.QPoint(round(x*v.width()),round(y*v.height()))
        assert v.rect().contains(pos),(pos,v.size())
        return pos

    def drag(dest, name="", release=True):
        start = screen(h.session.pose()["pos"])
        end = screen(dest)
        before = h.session.engine.data.qpos.copy()
        ctrl = h.session.engine.data.ctrl.copy()
        shape = v.size()
        QTest.mousePress(v,left,pos=start)
        assert d.dragging
        for step in range(1,6):
            QTest.mouseMove(v,start+(end-start)*step/5)
        refresh()
        assert d.dragging and d.preview is not None
        assert h.session.engine.viewport_overlay is None
        if release:
            QTest.mouseRelease(v,left,pos=end)
            refresh(name)
            assert not d.dragging
            assert v.size()==shape
        assert np.array_equal(before,h.session.engine.data.qpos)
        assert np.array_equal(ctrl,h.session.engine.data.ctrl)
        return d.preview

    def pose(deg):
        return d.arm.point(np.deg2rad(deg))

    try:
        refresh()
        start = h.session.pose()["pos"]
        target = pose([59,85])
        p1 = drag(target,"tip-drag")
        assert p1.valid and d.save.isEnabled() and d.go.isEnabled()
        results["target_pixel_error_mm"] = dist(p1.point,target)*1000
        assert results["target_pixel_error_mm"] < 4.
        QTest.mouseClick(d.save,left)
        refresh()
        wp = h.workbenches["waypoints"]
        assert wp.table.rowCount()==1 and wp.dirty
        row = wp.plan().points[-1][1]
        assert max(abs(row[k]-v0) for k,v0 in p1.targets.items()) < 1e-6
        path = h.project.root/"motions"/"drag.waypoints.json"
        assert wp.save_path(path), wp.status.text()
        assert wp.open_path(path) and wp.plan().points[-1][1] == row
        assert wp.close() and not d.preview
        assert h.session.pose()["pos"]==start
        h.activateWindow()
        QTest.qWait(30)
        refresh()
        # Keep the whole reach envelope visible for boundary cases.
        v.azimuth,v.elevation = 90.,-90.
        v.distance = 1.9
        v.center = d.arm.center.tolist()
        v.dirty = True
        refresh()
        near = drag(pose([116,90]))
        assert near.valid and near.status=="near",near.message
        QTest.mouseClick(d.cancel,left)
        for point in (d.arm.center+.62*d.arm.x,pose([135,82])):
            q = drag(point)
            assert q.status=="invalid" and not d.go.isEnabled() and not d.save.isEnabled(),q.message
            QTest.mouseClick(d.go,left)
            assert not h.session.trajectory_active
            QTest.mouseClick(d.cancel,left)
        assert not d.action.isChecked()
        drag(target,release=False)
        QTest.keyClick(h,C.Qt.Key.Key_Escape)
        assert not d.dragging and not d.preview
        QTest.mouseRelease(v,left,pos=screen(target))
        drag(target,release=False)
        W.QApplication.sendEvent(h,C.QEvent(C.QEvent.Type.WindowDeactivate))
        assert not d.dragging and not d.preview
        QTest.mouseRelease(v,left,pos=screen(target))
        drag(target,release=False)
        QTest.mouseRelease(v,left,pos=C.QPoint(-10,-10))
        assert not d.preview
        drag(target)
        h.session.set_target("J1",.54)
        QTest.mouseClick(d.go,left)
        assert not h.session.trajectory_active and not d.preview
        h._transport("reset")
        refresh()
        chosen=drag(target)
        QTest.mouseClick(d.go,left)
        assert h.session.trajectory_active and h.session.status=="running"
        refresh()
        assert not d.action.isEnabled()
        h.session.advance(1600)
        assert not h.session.trajectory_active
        results["after_motion_error_mm"]=dist(h.session.pose()["pos"],chosen.point)*1000
        assert results["after_motion_error_mm"] < 4
        results["cancelled"]=["Esc","deactivate","outside","other_owner"]
        h._transport("reset")
        refresh()
        drag(target)
        assert d.ghost and d.ghost.engine is h.session.engine
        h.session.transmission({"payload_kg":.15})
        refresh()
        assert d.ghost is None and d.preview is None and d.engine is h.session.engine
        assert v.tools.frame.model is h.session.engine.model
        results["replacement_engine_rebound"]=True
        wall_project = Project.open(ROOT/"examples/V2_J1_J2").save_as(folder/"with wall")
        wall_project.data["scene"].append(obstacle())
        wall_project.save()
        h.open_project(wall_project.root/"project.json")
        refresh()
        blocked=drag(pose([60,90]),"tip-obstacle")
        assert blocked.status=="blocked" and "wall" in blocked.contact["pair"]
        assert not d.go.isEnabled() and not d.save.isEnabled()
        assert not d.motion.scene.contacts(d.motion.scene.data)
        assert not h.session.engine.data.ncon
        results["intermediate_hit_only"]=blocked.contact["pair"]
        assert not h.session.trajectory_active
        for example in ("pose_stage","xy_obstacle","bench","V1_B125","V2_J1_J2"):
            next_project=Project.open(ROOT/"examples"/example).save_as(folder/("next-"+example))
            h.open_project(next_project.root/"project.json")
            refresh()
            assert d.preview is None and d.ghost is None
            assert d.button.isVisible()==(example not in ("pose_stage","xy_obstacle"))
        results.update(waypoint_roundtrip=True,stale_target_rejected=True,
                       disabled_nonplanar=True,project_changes=6,simulation_only=True)
        return results
    finally:
        with patch.object(W.QMessageBox,"question",return_value=W.QMessageBox.Discard):
            assert h.close()


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--report",type=Path)
    parser.add_argument("--images",type=Path)
    args=parser.parse_args()
    with TemporaryDirectory() as work:
        folder = Path(work)
        os.environ["ARMSTUDIO_SETTINGS_DIR"]=str(folder/"settings")
        app=W.QApplication([])
        app.setQuitOnLastWindowClosed(False)
        if app.platformName()=="offscreen":
            for filename in ("msyh.ttc","msyhbd.ttc","segoeui.ttf"):
                G.QFontDatabase.addApplicationFont("C:/Windows/Fonts/"+filename)
            app.setFont(G.QFont("Microsoft YaHei UI"))
        result=dict(qt=app.platformName(),geometry=geometry(folder),mouse=exercise(folder,args.images))
        report=json.dumps(result,ensure_ascii=False,indent=2)
        if args.report:
            args.report.write_text(report+"\n",encoding="utf8")
        print(report)
