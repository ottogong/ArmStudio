"""独立解析竖直滑轨与一代反向运动，核对输出、机械功、归档与桌面入口。"""
import argparse
import csv
import json
from math import isclose
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import cv2 as cv
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from desktop import await_condition
from plot_pixels import check_curves, configure_font
from studio.control import Session
from studio.motion_export import render_animation
from studio.project import Project
from studio.ui import MainWindow
from studio.workbench_motion_export import MotionExportDialog


SLIDE='''<mujoco>
 <compiler angle="radian"/>
 <option gravity="0 0 -9.81"/>
 <worldbody><body name="stand"><body name="mass">
  <inertial pos="0 0 0" mass=".2" diaginertia=".001 .001 .001"/>
  <joint name="lift" type="slide" axis="0 0 1" range="-.8 .8" actuatorfrcrange="-2.5 2.5"/>
  <site name="tip" size=".003"/>
 </body></body></worldbody>
 <actuator><position name="lift_motor" joint="lift" kp="100" forcerange="-3 3" ctrlrange="-.8 .8"/></actuator>
</mujoco>'''


def slide(folder):
    p=Project.create(folder/"升降实验")
    p.data["scene"]=[]
    p.save()
    (p.root/p.data["robot"]).write_text(SLIDE,encoding="utf8")
    mass=.2
    with Session(p) as s:
        s.set_target("lift",.6)
        s.wait(.18)
        j=s.joints()["lift"]
        d=j["drive"]
        steps=round(s.clock/s.dt)
        a=(2.5-mass*9.81)/mass
        distance=a*s.dt**2*steps*(steps+1)/2
        assert isclose(j["velocity"],a*s.clock,rel_tol=1e-10)
        assert isclose(j["value"],distance,rel_tol=1e-10)
        assert d["unit"]=="N" and d["actuator_effort"]==3 and d["joint_effort"]==2.5
        assert d["actuator_edge"]==d["joint_edge"]=="upper"
        assert isclose(d["positive_work_j"],distance*2.5,rel_tol=1e-12)
        assert d["negative_work_j"]==0 and isclose(d["limit_seconds"],.18)
        assert isclose(d["power_w"],j["velocity"]*2.5,rel_tol=1e-12)
        s.set_target("lift",-.6)
        s.wait(.01)
        reverse=s.joints()["lift"]["drive"]
        assert reverse["power_w"]<0 and reverse["negative_work_j"]<0
        assert reverse["actuator_edge"]==reverse["joint_edge"]=="lower"
        s.reset()
        clean=s.joints()["lift"]["drive"]
        assert all(clean[k]==0 for k in ("positive_work_j","negative_work_j","limit_seconds","power_w"))
    with Session(Project.open(ROOT/"examples/Arm500_R2")) as r2:
        joints=r2.joints()
        assert joints["jaw"]["drive"]["unit"]=="N" and joints["jaw_follower"]["drive"] is None
    return dict(mass_kg=mass,gravity_m_s2=9.81,duration_s=.18,steps=steps,distance_m=j["value"],
                independent_distance_m=distance,velocity_m_s=j["velocity"],drive=d,
                reverse_power_w=reverse["power_w"],reset_verified=True,r2_passive_jaw_verified=True)


def desktop(folder,screenshot,movie):
    p=Project.open(ROOT/"examples/V1_B125").save_as(folder/"一代驱动测试")
    host=MainWindow(p)
    host.show()
    try:
        host.script_clock.trigger()
        editor=host.show_tool("editor")
        editor.open_path(p.root/"scripts/03_drive_load.py")
        editor.activateWindow()
        editor.code.setFocus()
        QTest.qWait(80)
        editor.actions["run"].trigger()
        assert host.runner.active
        await_condition(lambda:not host.runner.active,"一代脚本没有完成",35)
        assert "脚本完成" in editor.output.toPlainText(),editor.output.toPlainText()
        log=host.runner.last_record
        d=host.session.joints()["J1"]["drive"]
        assert d["unit"]=="N·m" and d["peak_abs_effort"]==4 and d["limit_seconds"]>0
        assert d["negative_work_j"]<0<d["positive_work_j"]
        viewer=host.show_tool("runs")
        await_condition(lambda:not viewer.loader,"运行分析等待超时")
        if viewer.path!=log:
            viewer.load(log)
            await_condition(lambda:not viewer.loader,"一代记录未能载入")
        viewer.findChild(G.QAction,"runDriveLoad").trigger()
        panel=viewer.drive_window
        assert panel.isVisible() and panel.joints.currentText()=="J1"
        panel.slider.setValue(len(panel.rows)-1)
        assert panel.rows[-1]["positive_work_j"]==d["positive_work_j"]
        assert panel.rows[-1]["negative_work_j"]==d["negative_work_j"]
        assert "N·m" in panel.readout.text()
        panel.channel.setCurrentText("机械功率")
        assert any(r["power_w"]<0 for r in panel.rows) and any(r["power_w"]>0 for r in panel.rows)
        neg=min(range(len(panel.rows)),key=lambda i:panel.rows[i]["power_w"])
        panel.slider.setValue(neg)
        selected=panel.rows[neg]
        check_curves(panel.plot,1)
        if screenshot:
            QTest.qWait(40)
            assert panel.grab().save(str(screenshot))
        export=folder/"负载.csv"
        panel.export_csv(export)
        with export.open(encoding="utf-8-sig") as stream:
            data=list(csv.DictReader(stream))
        assert len(data)==len(panel.rows) and float(data[neg]["power_w"])==selected["power_w"]
        panel.pose.click()
        replay=host.show_tool("replay")
        await_condition(lambda:replay.replay and replay.time_s==selected["t"],"未定位到选中原始姿态")
        assert replay.segment==selected["motion_segment"]
        dlg=MotionExportDialog(replay)
        dlg.layout_mode.setCurrentIndex(1)
        signals=[tuple(dlg.signal.itemData(i)) for i in range(dlg.signal.count())]
        dlg.signal.setCurrentIndex(signals.index(("power","J1","hinge")))
        dlg.speed.setCurrentIndex(dlg.speed.findData(.25))
        settings=dlg.options()
        dlg.close()
        film=movie or folder/"J1负载.mp4"
        render_animation(log,film,settings,lambda:False,lambda *_:None)
        cap=cv.VideoCapture(str(film))
        try:
            nframes=int(cap.get(cv.CAP_PROP_FRAME_COUNT))
            assert nframes==settings.frames() and cap.set(cv.CAP_PROP_POS_FRAMES,nframes//2)
            okay,rgb=cap.read()
            assert okay and rgb.shape==(settings.height,settings.width,3)
        finally:
            cap.release()
        old=ROOT/"assets/motion/r2-grip/vision-transfer.jsonl"
        viewer.load(old)
        await_condition(lambda:not viewer.loader,"旧记录等待超时")
        assert not panel.rows and not panel.pose.isEnabled() and not panel.csv.isEnabled()
        return dict(sample_count=len(data),final=d,selected_s=selected["t"],
                    sampled_negative_power_w=selected["power_w"],csv_roundtrip=True,
                    jump_to_archived_pose=True,legacy_fields_blank=True,film_frames=nframes,
                    film_size=[settings.width,settings.height],film_fps=settings.fps,playback_speed=settings.speed)
    finally:
        assert host.close()
        host.deleteLater()
        C.QCoreApplication.sendPostedEvents(None,C.QEvent.Type.DeferredDelete)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--report",type=Path)
    parser.add_argument("--screenshot",type=Path)
    parser.add_argument("--movie",type=Path)
    args=parser.parse_args()
    app=W.QApplication([])
    configure_font(app)
    app.setQuitOnLastWindowClosed(False)
    with TemporaryDirectory() as tmp:
        folder=Path(tmp)
        result=dict(slide=slide(folder),b125=desktop(folder,args.screenshot,args.movie))
    out=json.dumps(result,ensure_ascii=False,indent=2)
    if args.report:
        args.report.write_text(out+"\n",encoding="utf8")
    print(out)
