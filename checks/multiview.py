"""Quantify optical correspondences in actual rendered images, UI and isolated project Python."""
import json
from math import cos, radians, sin
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch

import cv2
import numpy as np
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.control import Session
from studio.multiview import inspect_pixel, make_demo, save_group
from studio.project import Project
from studio.ui import MainWindow


def marker_center(frame):
    hsv=cv2.cvtColor(frame["bgr"],cv2.COLOR_BGR2HSV)
    mask=cv2.inRange(hsv,(140,65,40),(160,255,255))
    contours,_=cv2.findContours(mask,cv2.RETR_EXTERNAL,cv2.CHAIN_APPROX_SIMPLE)
    c=max(contours,key=cv2.contourArea)
    m=cv2.moments(c)
    return np.array([m["m10"]/m["m00"],m["m01"]/m["m00"]])


def wait(fn):
    start=monotonic()
    while not fn():
        W.QApplication.processEvents()
        QTest.qWait(5)
        if monotonic()-start>25:
            raise AssertionError("Qt / F5 等待超时")


def numeric(folder):
    p=make_demo(folder)
    rows=[]
    known_marker=np.array([-.024,-.076,.0018])
    with Session(p) as s:
        for target in (None,(-.38,-.16),(.12,-.28)):
            if target:
                s.set_target("shoulder",target[0])
                s.set_target("elbow",target[1])
                s.wait(.25)
            q=s.joints()
            shoulder,elbow=q["shoulder"]["value"],q["elbow"]["value"]
            group=s.capture_set(["overhead","link_cam"],depth=True,frames=["site:tip","camera:link_cam","camera:overhead"])
            assert group["poses"].time==group["time"]
            assert list(group["frames"])==["overhead","link_cam"] and group["time"]==s.engine.data.time
            for name,frame in group["frames"].items():
                assert frame["time"]==group["time"] and frame["depth"].dtype==np.float32
                assert np.array_equal(frame["bgr"],s.capture(name)["bgr"])
                np.testing.assert_allclose(frame["T_world_camera"],group["poses"].pose("camera:"+name)["T"],atol=1e-12)
            a,b=group["frames"].values()
            ca,cb=marker_center(a),marker_center(b)
            # Direct contour location in independent images, rather than projecting the same matrix twice.
            point=inspect_pixel(group,"overhead","link_cam",tuple(np.rint(ca).astype(int)))
            err=float(np.linalg.norm(np.array(point.target_pixel)-cb))
            world_err=float(np.linalg.norm(np.asarray(point.world)-known_marker))
            assert point.status=="consistent" and err<1.5 and world_err<.001,(point,err,world_err)
            # Independent FK of the two planar revolutes and the offset camera on its forearm.
            theta=shoulder+elbow
            R=np.array([[cos(theta),-sin(theta),0],[sin(theta),cos(theta),0],[0,0,1]])
            xyz=R@np.array([-.025,-.03,.30])+[.09*cos(shoulder),.09*sin(shoulder),.068]
            mount_err=float(np.linalg.norm(xyz-np.asarray(b["T_world_camera"])[:3,3]))
            assert mount_err<1e-8
            rows.append(dict(time_s=group["time"],shoulder_rad=shoulder,elbow_rad=elbow,left_center_px=ca.tolist(),
                right_center_px=cb.tolist(),reprojection_error_px=err,depth_difference_mm=point.residual_m*1000,
                marker_error_mm=world_err*1000,mount_fk_error_m=mount_err))
        assert np.linalg.norm(np.subtract(rows[0]["right_center_px"],rows[1]["right_center_px"]))>8
        save_group(group,folder/"带坐标.npz")
        with np.load(folder/"带坐标.npz",allow_pickle=False) as stored:
            encoded=json.loads(stored["metadata"].item())
            assert encoded["poses"]["site:tip"]==group["poses"].pose("site:tip")["T"]
        # Force the active native state forward between the two renders. The copied state stays unchanged.
        baseline=s.capture_set(depth=True)
        render=s.engine._capture_camera
        def step_between(name,depth,data):
            rendered=render(name,depth,data)
            if name=="overhead":
                s.step()
            return rendered
        with patch.object(s.engine,"_capture_camera",side_effect=step_between):
            frozen=s.capture_set(depth=True)
        assert s.engine.data.time>frozen["time"]==baseline["time"]
        for key,im in baseline["frames"].items():
            im2=frozen["frames"][key]
            assert np.array_equal(im2["bgr"],im["bgr"])
            np.testing.assert_equal(im2["depth"],im["depth"])
            assert im["T_world_camera"]==im2["T_world_camera"]
        assert frozen["joints"]==baseline["joints"] and frozen["sensors"]==baseline["sensors"]
        for names in ([],["overhead","unknown"],["overhead","overhead"],"overhead"):
            try:
                s.capture_set(names)
            except ValueError:
                pass
            else:
                raise AssertionError(names)
        assert s.capture_set(["overhead"])["frames"]["overhead"]["depth"] is None
        blocked=[]
        for y in range(55,426,10):
            for x in range(55,580,10):
                hit=inspect_pixel(frozen,"overhead","link_cam",(x,y))
                if hit.status=="occluded":
                    blocked.append(dict(uv=[x,y],depth_residual_mm=1000*hit.residual_m))
                    break
            if blocked:
                break
        assert blocked
        return dict(poses=rows,render_interleave_advanced_live_s=s.dt,frozen_arrays_equal=True,
                    occlusion=blocked[0])


def ui(root):
    seed=Project.open(ROOT/"examples/bench").save_as(root/"初始工程")
    owner=MainWindow(seed)
    owner.display_timer.stop()
    owner.script_clock.setChecked(True)
    try:
        tool=owner.show_tool("instruments")
        tool.tabs.setCurrentWidget(tool.pair)
        assert not tool.pair.capture.isEnabled()
        dest=root/"双相机 专用"
        dest.mkdir()
        with patch.object(W.QFileDialog,"getExistingDirectory",return_value=str(dest)):
            tool.pair.example.click()
        tool=owner.workbenches["instruments"]
        ui=tool.pair
        assert owner.project.root==dest and ui.group
        names=[b.currentText() for b in ui.combos]
        assert names==["overhead","link_cam"]
        first=ui.group
        def click_marker(side):
            view=ui.views[side]
            name=ui.combos[side].currentText()
            im=ui.group["frames"][name]
            center=marker_center(im)
            h,w=im["depth"].shape
            pix=view.pixmap()
            at=C.QPoint(round((center[0]+.5)*pix.width()/w+(view.width()-pix.width())/2),
                        round((center[1]+.5)*pix.height()/h+(view.height()-pix.height())/2))
            QTest.mouseClick(view,C.Qt.MouseButton.LeftButton,pos=at)
            assert "表面深度相符" in ui.readout.text(),ui.readout.text()
        W.QApplication.processEvents()
        click_marker(0)
        click_marker(1)
        assert ui.point[0]==1
        archive=root/"同一帧.npz"
        with patch.object(W.QFileDialog,"getSaveFileName",return_value=(str(archive),"")):
            ui.save.click()
        with np.load(archive,allow_pickle=False) as pack:
            meta=json.loads(pack["metadata"].item())
            for entry in meta["frames"]:
                frame=first["frames"][entry["name"]]
                np.testing.assert_equal(pack[entry["depth_key"]],frame["depth"])
                assert np.array_equal(pack[entry["bgr_key"]],frame["bgr"]) and entry["T_world_camera"]==frame["T_world_camera"]
        ui.combos[1].setCurrentText("overhead")
        assert not ui.capture.isEnabled() and ui.group is None
        ui.combos[1].setCurrentText("link_cam")
        ui.capture.click()
        click_marker(0)
        assert tool.grab().save(str(ROOT/"evidence/multiview-window.png"))
        # Run the shipped project example through the actual editor action and its separate worker.
        editor=owner.show_tool("editor")
        script=dest/"scripts/04_capture_set.py"
        editor.open_path(script)
        editor.actions["run"].trigger()
        wait(lambda:not owner.runner.active)
        assert owner.runner.last_result=="脚本完成",owner.runner.last_failure
        log=owner.runner.last_record.read_text("utf8")
        assert "consistent" in log and "link_cam" in log and "末端世界位置" in log
        return dict(f5_succeeded=True,selected=names,archive_lossless=True,probe_from_both_views=True)
    finally:
        owner.close()


if __name__=="__main__":
    app=W.QApplication([])
    if os.environ.get("QT_QPA_PLATFORM")=="offscreen" and Path("C:/Windows/Fonts/msyh.ttc").is_file():
        G.QFontDatabase.addApplicationFont("C:/Windows/Fonts/msyh.ttc")
        app.setFont(G.QFont("Microsoft YaHei",9))
    with TemporaryDirectory() as temp:
        root=Path(temp)
        report=dict(geometry=numeric(root/"台架"),gui=ui(root))
    out=json.dumps(report,ensure_ascii=False,indent=2)
    (ROOT/"evidence/multiview.json").write_text(out+"\n",encoding="utf8")
    print(out)
