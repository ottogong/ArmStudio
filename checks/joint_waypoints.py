"""Verify waypoint targets against every real physics step and exercise the Qt tool and editor."""
from hashlib import sha256
import json
from math import degrees
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest.mock import patch

from PySide6 import QtCore as C, QtGui as G, QtTest as T, QtWidgets as W

APP=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(APP))
from studio.control import Session
from studio.project import Project
from studio.ui import MainWindow
from studio.waypoints import Plan, TargetCurve


def captures(session):
    return {n:j["target"] for n,j in session.joints().items() if j["target"] is not None}


def sample(session):
    neutral=captures(session)
    rows=[]
    signs=(1.,-1.,.5)
    for i,factor in enumerate(signs,1):
        goal={}
        for k,(n,first) in enumerate(neutral.items()):
            j=session.joints()[n]
            if j["kind"]=="slide":
                goal[n]=(.004,.002,.006)[i-1]
            else:
                goal[n]=first+factor*(.14+.025*k)
        rows.append((i*.42,goal))
    return Plan(session.waypoint_model(),rows).validate()


def physics(project):
    with Session(project) as s:
        plan=sample(s)
        curve=TargetCurve(captures(s),plan.points)
        if "--write-examples" in sys.argv and project.root.name in ("V1_B125","Arm500_R2"):
            out=project.root/"motions/关节往返.waypoints.json"
            plan.save(out,sha256(out.read_bytes()).hexdigest() if out.exists() else None)
        s.schedule(plan.points)
        s.start()
        largest={n:0. for n in captures(s)}
        count=0
        while s.trajectory_active:
            s.step()
            count+=1
            for n,now in captures(s).items():
                largest[n]=max(largest[n],abs(now-curve.value(n,s.clock)))
        assert all(v<1e-11 for v in largest.values())
        command_end={n:j["value"] for n,j in s.joints().items() if j["target"] is not None}
        s.wait(.35)
        settled={n:j["value"] for n,j in s.joints().items() if j["target"] is not None}
        target=plan.points[-1][1]
        for name in target:
            assert abs(settled[name]-target[name])<(.0012 if s.joints()[name]["kind"]=="slide" else .025),(name,settled,target)
        if "jaw_follower" in s.joints():
            assert "jaw_follower" not in target
        return dict(steps=count,dt=s.dt,planned_final=target, actual_at_target_end=command_end,
                    actual_after_350ms=settled, max_curve_vs_each_physics_step=largest)


def until(app,check,timeout=8.):
    end=monotonic()+timeout
    while monotonic()<end:
        app.processEvents()
        if check():
            return
        sleep(.008)
    raise AssertionError("等待 Qt 操作超时")


def main():
    app=W.QApplication.instance() or W.QApplication([])
    report={"engines":{},"qt":{}}
    projects={}
    for folder in ("V1_B125","bench","Arm500_R2"):
        project=Project.open(APP/"examples"/folder)
        projects[folder]=project
        report["engines"][folder]=physics(project)
    with TemporaryDirectory(prefix="waypoint-") as folder:
        root=Path(folder)
        for modelname in ("V1_B125","Arm500_R2"):
            project=projects[modelname].save_as(root/modelname)
            host=MainWindow(project)
            host.show()
            app.processEvents()
            host.physics_timer.stop()
            host.display_timer.stop()
            action=host.findChild(G.QAction,"action_waypoints")
            action.trigger()
            win=host.workbenches["waypoints"]
            s=host.session
            win.spacing.setValue(.35)
            win.capture_btn.click()
            assert win.table.rowCount()==1 and win.dirty and s.clock==0
            initial=win.plan().points[0]
            template=sample(s).points
            name=win.names[0]
            col=win.names.index(name)+1
            win.table.item(0,col).setText(str(degrees(template[0][1][name])))
            for drive,value in template[1][1].items():
                s.set_target(drive,value)
            s.wait(.42)
            s.pause()
            win.capture_btn.click()
            assert win.table.rowCount()==2,win.status.text()
            measured=win.plan().points[1][1].copy()
            for n,actual in measured.items():
                assert abs(s.joints()[n]["value"]-actual)<1e-12
            times=[t for t,_ in win.plan().points]
            win.table.selectRow(1)
            win.up.click()
            assert win.plan().points[0][1]==measured and [t for t,_ in win.plan().points]==times
            win.down.click()
            win.table.item(1,0).setText("0.17")
            assert not win.execute_btn.isEnabled() and "严格递增" in win.status.text()
            win.table.item(1,0).setText(".85")
            last=win.table.item(0,col).text()
            win.table.item(0,col).setText("99999")
            assert not win.execute_btn.isEnabled() and "超出范围" in win.status.text()
            win.table.item(0,col).setText(last)
            for n,value in template[2][1].items():
                kind=win.kind(n)
                win.table.item(1,win.names.index(n)+1).setText(str(degrees(value) if kind=="hinge" else value*1000))
            if "jaw" in win.names:
                assert win.table.horizontalHeaderItem(win.names.index("jaw")+1).text()=="jaw (mm)"
                assert "jaw_follower" not in win.names
            win.slider.setValue(500)
            assert "目标" in win.cursor.text() and s.status=="paused"
            before_clock=s.clock
            path=project.root/"motions/test.waypoints.json"
            assert win.save_path(path)
            saved=win.plan().points
            cells=win.table.rowCount()
            win.table.item(1,0).setText("1.1")
            cancel=W.QMessageBox.StandardButton.Cancel
            discard=W.QMessageBox.StandardButton.Discard
            with patch.object(W.QMessageBox,"question",return_value=cancel):
                win.new()
                assert win.dirty and win.table.rowCount()==cells
                assert not win.open_path(path)
                assert not win.close()
                T.QTest.keyClick(win,C.Qt.Key_Escape)
                assert win.isVisible() and win.dirty
            ext=path.read_bytes()+b"\n"
            path.write_bytes(ext)
            assert not win.save_path(path) and path.read_bytes()==ext
            with patch.object(W.QMessageBox,"question",return_value=discard):
                assert win.open_path(path)
            assert win.plan().points==saved and s.clock==before_clock
            # Open a syntactically valid different model without losing the current source.
            alt=root/modelname/"motions/foreign.waypoints.json"
            wrong=json.loads(path.read_text(encoding="utf8"))
            wrong["model"]["xml_sha256"]="0"*64
            alt.write_text(json.dumps(wrong),encoding="utf8")
            assert not win.open_path(alt) and win.path==path and win.plan().points==saved
            # A changed start refreshes the curve but does not start the engine.
            s.set_target(name,captures(s)[name]+.03)
            win.execute_btn.click()
            assert win.run is None and s.status=="paused" and "起点已变化" in win.status.text()
            win.execute_btn.click()
            assert s.trajectory_active and win.run
            s.advance(32)
            win.observe()
            win.pause_btn.click()
            t=s.clock
            s.advance(100)
            assert s.clock==t and s.trajectory_active
            win.pause_btn.click()
            s.advance(25)
            win.observe()
            win.stop_btn.click()
            assert s.status=="paused" and not s.trajectory_active and not win.run
            assert all(abs(s.joints()[n]["target"]-s.joints()[n]["value"])<1e-12 for n in win.names)
            win.refresh_start()
            win.execute_btn.click()
            assert s.trajectory_active
            s.advance(30)
            win.observe()
            s.set_target(name,captures(s)[name]-.01)
            takeover=captures(s)
            win.stop_owned()
            assert captures(s)==takeover and s.status=="running"
            s.pause()
            win.refresh_start()
            win.execute_btn.click()
            host.physics_timer.start()
            until(app,lambda:win.run is None)
            host.physics_timer.stop()
            assert "目标已发完" in win.status.text() and len(win.actual)>5
            assert captures(s)==saved[-1][1]
            observed={n:s.joints()[n]["value"] for n in win.names}
            win.slider.setValue(800)
            if modelname=="Arm500_R2":
                win.axis.setCurrentText("jaw")
                assert win.grab().save(str(APP/"evidence/joint-waypoints-window.png"))
            win.export_btn.click()
            exported=win.last_export
            assert exported.is_file() and "arm.trajectory(POINTS)" in exported.read_text(encoding="utf8")
            host.findChild(G.QAction,"action_editor").trigger()
            editor=host.workbenches["editor"]
            editor.open_path(exported)
            assert editor.path==exported and "check_model" in editor.code.toPlainText()
            host.physics_timer.start()
            editor.actions["run"].trigger()
            until(app,lambda:host.runner.active)
            until(app,lambda:not host.runner.active)
            host.physics_timer.stop()
            log=Path(host.runner.last_record)
            end_record=json.loads(log.read_bytes().splitlines()[-1])
            assert "完成" in str(end_record),end_record
            assert captures(s)==saved[-1][1]
            # Stop only the owned trajectory when a different ordinary script takes over.
            win.refresh_start()
            win.execute_btn.click()
            assert s.trajectory_active
            other=project.root/"scripts/instant.py"
            other.write_text("print('已接管')\n",encoding="utf8")
            host.run_script(other)
            assert not win.run and not s.trajectory_active
            host.physics_timer.start()
            until(app,lambda:not host.runner.active)
            host.physics_timer.stop()
            old=win.plan().points
            compiled=s.waypoint_model()
            xml=project.root/project.data["robot"]
            xml.write_bytes(xml.read_bytes()+b"\n")
            assert s.waypoint_model()==compiled
            host._change(lambda p:p.data.update(timestep=p.data["timestep"]*.5))
            win.observe()
            assert not win.execute_btn.isEnabled() and win.plan().points==old
            assert host.session.waypoint_model()["xml_sha256"]!=compiled["xml_sha256"]
            assert not win.open_path(path)
            assert win.path==path
            initial_targets=captures(host.session)
            host.physics_timer.start()
            host.run_script(exported)
            until(app,lambda:not host.runner.active)
            host.physics_timer.stop()
            failure=Path(host.runner.last_record).read_text(encoding="utf8")
            assert "模型定义" in failure and captures(host.session)==initial_targets
            report["qt"][modelname]=dict(captured_joints=win.names,
                row_times_s=[t for t,_ in saved],actual_after_gui_schedule=observed,
                start_recheck=True, rejects_wrong_model=True, preserves_dirty_on_cancel=True,
                rejects_external_overwrite=True, pause_freezes_fixed_time=True,
                stop_holds_feedback=True, honours_manual_and_script_takeover=True,
                editor_run_ended=end_record, changed_session_disables_old_plan=True,
                script_rejects_reloaded_model=True, compiled_model_stable_until_reload=True)
            host.close()
            app.processEvents()
    (APP/"evidence/joint-waypoints.json").write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf8")
    print(json.dumps(report,ensure_ascii=False))


if __name__=="__main__":
    main()
