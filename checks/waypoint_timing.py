"""以实际关节目标的逐步差分，核对转轴和滑轨的指令速度、加速度及重新定时。"""
import argparse
import json
from math import ceil, isclose, sqrt
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import numpy as np
from PySide6 import QtCore as C, QtWidgets as W
from PySide6.QtTest import QTest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from desktop import await_condition
from studio import robot
from studio.control import Session
from studio.motion_timing import urdf_speed_hints
from studio.project import Project
from studio.ui import MainWindow
from studio.urdf import ImportOptions
from studio.waypoints import LIMITED_FORMAT, Plan
from studio.workbench_timing import TimingDialog


def create(folder):
    p=Project.create(folder/"旋转与平移限速")
    p.data["scene"]=[]
    robot.import_robot(p,ROOT/"assets/import/rotary_gripper.urdf",ImportOptions(continuous={"wrist":(-3.,3.)}))
    p.save()
    return p


def measure(session,points,limits):
    dt=session.dt
    names=list(limits)
    joints=session.joints()
    prev=np.array([joints[n]["target"] for n in names])
    history=[prev]
    end=session.schedule(points,limits=limits)
    session.start()
    while session.clock+1e-10<end:
        session.step()
        history.append([session.joints()[n]["target"] for n in names])
    diff=np.diff(history,axis=0)/dt
    # 静止前后各附一帧零速度，核对进入与离开每段时的指令差分。
    acc=np.diff(np.vstack([np.zeros(len(names)),diff,np.zeros(len(names))]),axis=0)/dt
    vmax=np.max(np.abs(diff),axis=0)
    amax=np.max(np.abs(acc),axis=0)
    for i,n in enumerate(names):
        assert vmax[i]<=limits[n]["speed"]+1e-9
        assert amax[i]<=limits[n]["acceleration"]+1e-7
    return dict(end_s=end,steps=len(diff),speed=dict(zip(names,vmax)),acceleration=dict(zip(names,amax)))


def verify(folder,screenshot):
    p=create(folder)
    pts=[(.05,{"wrist":.7,"jaw":.015}),(.099,{"wrist":-.35,"jaw":.003})]
    limits={"wrist":{"speed":1.4,"acceleration":4.0},"jaw":{"speed":.05,"acceleration":.025}}
    with Session(p) as s:
        hints=urdf_speed_hints(s)
        assert hints=={"jaw":.05,"wrist":1.4},hints
        starts={n:v["target"] for n,v in s.joints().items() if v["target"] is not None}
        plan=Plan(s.waypoint_model(),pts,limits)
        timed=plan.timed(starts)
        wanted=[]
        prior=starts
        for _,pose in pts:
            requirements=[f for n in limits for f in (1.5*abs(pose[n]-prior[n])/limits[n]["speed"],
                sqrt(6*abs(pose[n]-prior[n])/limits[n]["acceleration"]))]
            wanted.append(ceil(max(requirements)/s.dt-1e-12)*s.dt)
            prior=pose
        assert np.allclose([t for t,_ in timed],np.cumsum(wanted),rtol=0,atol=1e-12)
        actual=measure(s,pts,limits)
        assert isclose(actual["end_s"],sum(wanted),abs_tol=1e-12)
        s.reset()
        original_end=s.schedule(pts)
        for bad in ({"paired_jaw":{"speed":.1}},{"wrist":{"speed":0}},{"wrist":{"acceleration":float("nan")}}):
            try:
                s.schedule(pts,limits=bad)
            except ValueError:
                pass
            else:
                raise AssertionError(bad)
            assert s.trajectory_active and original_end==s._motion[1][-1]
        assert original_end==pts[-1][0]
        # 只发部分关节时，未提及的驱动保持原目标。
        s.set_target("wrist",.62)
        s.schedule([(.1,{"jaw":.012})],limits)
        s.start()
        s.advance(10)
        assert s.joints()["wrist"]["target"]==.62
        s.reset()
        speed_end=s.schedule([(.01,{"wrist":.60})],limits={"wrist":{"speed":.80}})
        assert isclose(speed_end,1.126,rel_tol=0,abs_tol=1e-12)
        s.start()
        values=[s.joints()["wrist"]["target"]]
        for _ in range(round(speed_end/s.dt)):
            s.step()
            values.append(s.joints()["wrist"]["target"])
        speed_peak=max(np.diff(values))/s.dt
        assert .799 < speed_peak <= .80000001
    host=MainWindow(p)
    host.show()
    try:
        tool=host.show_tool("waypoints")
        tool.load_rows(pts)
        tool.update_plan()
        untouched=tool.plot.curve.times[-1]
        assert untouched==pts[-1][0]
        def fill():
            dlg=W.QApplication.activeModalWidget()
            assert isinstance(dlg,TimingDialog)
            dlg.use_model.click()
            for i,n in enumerate(dlg.names):
                text=dlg.shown(n,limits[n]["acceleration"])
                dlg.axes.item(i,2).setText(text)
            assert dlg.preview.rowCount()==2
            if screenshot:
                assert dlg.grab().save(str(screenshot))
            dlg.accept()
        C.QTimer.singleShot(50,fill)
        tool.timing_btn.click()
        assert abs(tool.plot.curve.times[-1]-actual["end_s"])<1e-9
        path=p.root/"motions"/"已限制.waypoints.json"
        path.parent.mkdir(exist_ok=True)
        assert tool.save_path(path)
        assert json.loads(path.read_text(encoding="utf8"))["format"]==LIMITED_FORMAT
        assert tool.open_path(path) and all(isclose(tool.limits[n]["acceleration"],limits[n]["acceleration"],rel_tol=1e-9) for n in limits)
        # 导出的普通 Python 在开始时使用不同的驱动目标，从该现场情况重算首段。
        tool.export()
        assert tool.last_export.is_file()
        host.script_clock.trigger()
        host.session.set_target("wrist",-.60)
        host.session.set_target("jaw",.015)
        start={n:v["target"] for n,v in host.session.joints().items() if v["target"] is not None}
        changed=tool.plan().timed(start)[-1][0]
        assert abs(changed-actual["end_s"])>.1
        editor=host.show_tool("editor")
        editor.open_path(tool.last_export)
        editor.actions["run"].trigger()
        await_condition(lambda:not host.runner.active,"导出的限速程序未结束",30)
        assert "脚本完成" in editor.output.toPlainText() and isclose(host.session.clock,changed,abs_tol=1e-8)
        assert all(isclose(host.session.joints()[n]["target"],v,abs_tol=1e-10) for n,v in pts[-1][1].items())
        return dict(urdf_declared_speeds=hints,authored_end_s=pts[-1][0],segment_durations_s=wanted,
                    from_initial=actual,export_from_changed_start_s=changed,invalid_kept_live_trajectory=True,
                    sparse_commands_preserve_other_axes=True,speed_only_peak_rad_s=speed_peak,
                    speed_only_end_s=speed_end,persisted_format=LIMITED_FORMAT)
    finally:
        host.close()


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--report",type=Path)
    parser.add_argument("--screenshot",type=Path)
    args=parser.parse_args()
    app=W.QApplication([])
    app.setQuitOnLastWindowClosed(False)
    with TemporaryDirectory() as tmp:
        data=verify(Path(tmp),args.screenshot)
    result=json.dumps(data,indent=2,ensure_ascii=False)
    if args.report:
        args.report.write_text(result+"\n",encoding="utf8")
    print(result)
