"""在隔离的临时工程中，从主视口按钮和键盘验证毫米定位。"""
import argparse
import json
from math import dist
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch
from time import monotonic, sleep
import xml.etree.ElementTree as ET

import numpy as np
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.project import Project
from studio.ui import MainWindow
from studio.scene import make_object


def exercise(work,images):
    source = Project.open(ROOT/"examples"/"V2_J1_J2")
    host = MainWindow(source.save_as(work/"V2"))
    host.physics_timer.stop()
    host.display_timer.stop()
    host.resize(900,570)
    host.show()
    host.activateWindow()
    QTest.qWait(70)
    tip,view = host.tip_drag,host.viewport
    left = C.Qt.MouseButton.LeftButton
    key = C.Qt.Key
    report = {}

    def refresh():
        W.QApplication.processEvents()
        host._display()
        assert not host._render_failed,host.console.toPlainText()

    def click(widget):
        assert widget.isEnabled() and widget.isVisible(),widget.objectName()
        QTest.mouseClick(widget,left)
        W.QApplication.processEvents()

    def xyz(point):
        for entry,value in zip(box.fields,point):
            entry.setFocus()
            entry.selectAll()
            QTest.keyClicks(entry,f"{1000*value:.8f}")
        QTest.keyClick(box.fields[-1],key.Key_Return)
        assert tip.preview is not None
        return tip.preview

    def immutable():
        assert not host.session.trajectory_active
        assert np.array_equal(before,host.session.engine.data.qpos)
        assert np.array_equal(ctrl,host.session.engine.data.ctrl)
        assert host.session.clock==clock

    def screenshot(widget,filename):
        if images:
            assert widget.grab().save(str(images/(filename+".png")))

    try:
        refresh()
        shape = view.size()
        menu = tip.precision_menu
        assert tip.precision_action in menu.actions()
        def select_action():
            if menu.isVisible():
                QTest.mouseClick(menu,left,pos=menu.actionGeometry(tip.precision_action).center())
        C.QTimer.singleShot(100,select_action)
        click_at = C.QPoint(tip.button.width()-3,tip.button.height()//2)
        QTest.mousePress(tip.button,left,pos=click_at)
        QTest.mouseRelease(tip.button,left,pos=click_at)
        QTest.qWait(140)
        box = tip.precision
        assert box and box.isVisible() and view.size()==shape
        assert all(box.rect().contains(box.mapFromGlobal(w.mapToGlobal(w.rect().center())))
                   for w in (*box.fields,box.apply,box.take,*box.buttons,box.grid,box.align))
        report.update(qt=W.QApplication.platformName(),scale=box.devicePixelRatioF(),
                      main_size=[host.width(),host.height()],view_before_after=[shape.width(),shape.height()],
                      palette=[box.width(),box.height()])
        before = host.session.engine.data.qpos.copy()
        ctrl = host.session.engine.data.ctrl.copy()
        clock = host.session.clock
        click(box.take)
        start = tip.preview.point.copy()
        assert dist(start,host.session.pose()["pos"])<1e-12
        increments = []
        for i,mm in enumerate((.1,1.,5.)):
            box.step.setCurrentIndex(i)
            original = tip.preview.point.copy()
            for btn,axis,expected in zip(box.buttons,(tip.plane.u,tip.plane.u,tip.plane.v,tip.plane.v),(-mm,mm,-mm,mm)):
                prior = tip.preview.point.copy()
                click(btn)
                assert tip.preview.valid
                assert np.linalg.norm((tip.preview.point-prior)*1000-axis*expected)<1e-8
            assert dist(tip.preview.point,original)<1e-12
            increments.append(mm)
        report["four_directions_mm"]=increments
        box.grid.setCurrentIndex(box.grid.findData(5.))
        target = tip.arm.point(np.deg2rad([59,85]))
        assert xyz(target).valid and dist(tip.preview.point,target)<1e-10
        click(box.align)
        snap = tip.plane.uv_mm(tip.preview.point)
        assert np.max(abs(snap/5-np.rint(snap/5)))<1e-8
        assert .01<dist(tip.preview.point,target)*1000<3.55
        report.update(exact_xyz_mm=(target*1000).tolist(),snapped_uv_mm=snap.tolist())
        xyz(target)
        first = box.fields[0]
        first.setFocus()
        first.setCursorPosition(2)
        QTest.keyClick(first,key.Key_Left)
        assert first.cursorPosition()==1
        QTest.keyClick(first,key.Key_Escape)
        assert not box.isVisible() and tip.preview.valid
        # A vertical view ray is poorly conditioned in side view; exact input stays usable.
        view.azimuth,view.elevation = 90.,0.
        view.center = tip.arm.center.tolist()
        view.distance = 1.3
        view.dirty = True
        refresh()
        tip.precision_action.trigger()
        assert xyz(target).valid
        z = box.fields[-1]
        z.selectAll()
        QTest.keyClicks(z,"nan")
        assert not tip.go.isEnabled() and not tip.save.isEnabled()
        QTest.keyClick(z,key.Key_Return)
        assert "有限数" in box.status.text()
        diagnostics = [box.status.text()]
        for point,required in ((target+.001*tip.arm.normal,"运动平面"),
                               (tip.arm.center+.62*tip.arm.x,"可达范围"),
                               (tip.arm.point(np.deg2rad([135,82])),"限位")):
            preview = xyz(point)
            assert not preview.valid and required in preview.message
            assert not tip.go.isEnabled() and not tip.save.isEnabled() and not tip.test.isEnabled()
            diagnostics.append(preview.message)
        immutable()
        # Drag Snap uses the same plane grid as the explicit Align action.
        xyz(target)
        box.close()
        view.elevation = -90.
        view.dirty = True
        refresh()
        uv = view.tools.frame.project(target)
        at = C.QPoint(round(uv[0]*view.width()),round(uv[1]*view.height()))
        assert view.rect().contains(at)
        QTest.mouseClick(view,left,pos=at)
        assert tip.preview.valid,tip.preview
        angles = tip.plane.uv_mm(tip.preview.point)/5
        assert np.allclose(angles,np.rint(angles),atol=1e-7)
        immutable()
        tip.precision_action.trigger()
        chosen = xyz(target)
        assert chosen.valid
        refresh()
        screenshot(box,"tip-precision-palette")
        # Save, test and move must consume the same inverse-kinematics result.
        click(tip.save)
        wp = host.workbenches["waypoints"]
        row = wp.plan().points[-1][1]
        assert wp.save_path(host.project.root/"motions"/"precise.waypoints.json")
        wp.close()
        assert max(abs(v-row[k]) for k,v in chosen.targets.items())<1e-6
        immutable()
        tip.precision_action.trigger()
        xyz(target)
        click(tip.test)
        assert tip.trial.plan[0][0][1]==chosen.targets
        deadline = monotonic()+15
        while tip.trial.future is not None and monotonic()<deadline:
            W.QApplication.processEvents()
            sleep(.015)
        assert tip.trial.result and tip.trial.result.ok,tip.trial.summary.text()
        trial_samples = len(tip.trial.result.samples)
        immutable()
        click(tip.trial.leave)
        host.resize(1240,780)
        view.center=np.mean([start,target,tip.arm.center],axis=0).tolist()
        view.distance=.85
        view.azimuth,view.elevation=315.,-61.
        view.dirty=True
        refresh()
        screenshot(view,"tip-precision-target")
        click(tip.go)
        assert host.session.trajectory_active
        host.session.advance(1600)
        end_error = dist(host.session.pose()["pos"],target)*1000
        assert end_error < 4.
        report.update(trial_samples=trial_samples,after_move_error_mm=end_error,
                      saved_angles_rad=row,side_view=True,mouse_snap=True,
                      before_confirm_live_state_unchanged=True)
        host._transport("reset")
        refresh()
        tip.precision_action.trigger()
        xyz(target)
        host.session.reset()
        refresh()
        assert tip.preview is None and not box.isVisible()

        custom = source.save_as(work/"倾斜和加长")
        custom.data["base"].update(pos=[.05,-.1,.19],euler=[.3,-.22,.7])
        xml = custom.root/custom.data["robot"]
        tree = ET.parse(xml)
        tree.find(".//body[@name='forearm']").set("pos",".32 0 -.001")
        tree.write(xml,encoding="utf-8")
        custom.save()
        host.open_project(custom.root/"project.json")
        refresh()
        tip.precision_action.trigger()
        assert not tip.grid_mm and tip.preview is None
        click(box.take)
        tilted = tip.preview.point.copy()
        box.step.setCurrentIndex(box.step.findData(5.))
        click(box.buttons[3])
        delta = 1000*(tip.preview.point-tilted)
        assert tip.preview.valid,tip.preview.message
        assert abs(delta@tip.plane.v-5.)<1e-8 and abs(delta[2])>.05
        assert abs(delta@tip.arm.normal)<1e-8 and abs(tip.arm.upper-.32)<1e-9
        assert np.allclose(tip.plane.uv_mm(tip.plane.origin),[0,0],atol=1e-9)
        box.grid.setCurrentIndex(box.grid.findData(1.))
        click(box.align)
        uv = tip.plane.uv_mm(tip.preview.point)
        assert np.max(abs(uv-np.rint(uv)))<1e-8
        assert abs((tip.preview.point-tip.arm.center)@tip.arm.normal)<1e-10
        up = tip.preview.point+.0001*tip.arm.normal
        assert not xyz(up).valid and "+0.1000 mm" in tip.preview.message
        report.update(tilted_lengths_mm=[tip.arm.upper*1000,tip.arm.fore*1000],
                      tilted_v5_world_delta_mm=delta.tolist(),tilted_snapped_uv_mm=uv.tolist())
        wall = source.save_as(work/"V2_wall")
        block = make_object("wall","obstacle")
        block.update(size=[.03,.03,.22],pos=[.145,-.005,.11])
        wall.data["scene"].append(block)
        wall.save()
        host.open_project(wall.root/"project.json")
        refresh()
        tip.precision_action.trigger()
        blocked = xyz(tip.arm.point(np.deg2rad([60,90])))
        assert blocked.status=="blocked" and "wall" in blocked.contact["pair"]
        assert not any(b.isEnabled() for b in (tip.go,tip.test,tip.save))
        assert not host.session.trajectory_active
        diagnostics.append(blocked.message)
        nonsupported = Project.open(ROOT/"examples"/"xy_obstacle").save_as(work/"slides")
        host.open_project(nonsupported.root/"project.json")
        refresh()
        assert not box.isVisible() and not tip.precision_action.isEnabled()
        report.update(diagnostics=diagnostics,reset_invalidates_preview=True,
                      model_switch_clears_grid=True,sliding_model_disabled=True)
        return report
    finally:
        with patch.object(W.QMessageBox,"question",return_value=W.QMessageBox.Discard):
            assert host.close()


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--images",type=Path)
    parser.add_argument("--report",type=Path)
    args=parser.parse_args()
    with TemporaryDirectory() as tmp:
        os.environ["ARMSTUDIO_SETTINGS_DIR"]=str(Path(tmp)/"settings")
        app=W.QApplication([])
        app.setQuitOnLastWindowClosed(False)
        if app.platformName()=="offscreen":
            for filename in ("msyh.ttc","msyhbd.ttc","segoeui.ttf"):
                G.QFontDatabase.addApplicationFont("C:/Windows/Fonts/"+filename)
            app.setFont(G.QFont("Microsoft YaHei UI"))
        if args.images:
            args.images.mkdir(parents=True,exist_ok=True)
        result=exercise(Path(tmp),args.images)
        if args.report:
            args.report.write_text(json.dumps(result,indent=2,ensure_ascii=False)+"\n","utf-8")
        print(json.dumps(result,ensure_ascii=True))
