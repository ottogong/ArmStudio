"""V2 软件摇杆长停顿，从示教提取、Windows F5 到独立无渲染终端。"""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import os
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter
import traceback

import numpy as np

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))


def exercise(folder):
    from PySide6 import QtCore as C,QtGui as G,QtWidgets as W
    from PySide6.QtTest import QTest
    from checks.desktop import await_condition
    from studio.gamepad import Binding,Jog,PadState
    from studio.project import Project
    from studio.teach import export_teach
    from studio.teach_keyframes import Recording,Take,TeachingModel
    from studio.teach_keyframes_draft import DraftStorage
    from studio.ui import MainWindow
    from studio.workbench_teach import TeachExportDialog
    app=W.QApplication([])
    project=Project.open(ROOT/"examples/V2_J1_J2").save_as(folder/"保留原文件的个人 V2")
    host=MainWindow(project)
    host.show()
    host.physics_timer.stop()
    session=host.session
    host.teach_action.trigger()
    source=session.teach.last_record
    jog=Jog(session)
    jog.arm([Binding("LX","J1",.75),Binding("LY","J2",.6)],.04)
    jog.poll(PadState())
    spans=[]
    # Stroke lengths are 20 ms reports. The second duration is the interval after neutral/release.
    strokes=[("LX",.12,6,11.326),("LX",.21,5,25.212),("LY",.25,18,33.216),
             ("LY",-.4,65,1.78),("LX",-.24,39,52.538),("LY",.12,20,0)]
    try:
        for name,value,reports,hold_s in strokes:
            for _ in range(reports):
                session.advance(10)
                jog.poll(PadState({name:value},True))
            jog.poll(PadState())
            jog.poll(PadState())
            time=session.clock
            session.pause()
            session.advance(250)
            assert session.clock==time
            session.start()
            first=round(time/session.dt)
            session.advance(round(hold_s/session.dt))
            if hold_s:
                spans.append((first+1,round(session.clock/session.dt)))
        host.teach_action.trigger()
        session.reset()
        host.teach_action.trigger()
        second=session.teach.last_record
        session.wait(.012)
        session.reset()
        assert second!=source and Recording.read(second).summaries()[0]["end"]==.012
        original=sha256(source.read_bytes()).hexdigest()
        rec=Recording.read(source)
        take=rec.take(TeachingModel.capture(session))
        for steps in (249,250):
            raw=np.tile(take.raw[0],(steps+5,1))
            raw[2:steps+3,0]+=.001
            small=Take(take.model,raw,False,"软件边界",0).extract(radius_ms=0)
            assert (2 in small.keys and steps+2 in small.keys)==(steps==250)
        old=take.extract(preserve_holds=False)
        legacy=[np.rad2deg(np.ptp(old.fitted[a+20:b-20],axis=0)).tolist() for a,b in spans]
        assert max(max(vals) for vals in legacy)>.3
        dialog=TeachExportDialog(host)
        dialog.show()
        dialog.load(source)
        panel=dialog.fit
        times=[]
        heartbeat=C.QTimer(interval=25)
        heartbeat.timeout.connect(lambda:times.append(perf_counter()))
        heartbeat.start()
        await_condition(lambda:panel.preview is not None,"长示教未导入")
        assert panel.holds.isChecked()
        ready=panel.preview
        single_axis_holds=0
        for k,values in enumerate(take.raw.T):
            first=0
            for last in [*np.flatnonzero(np.diff(values)),len(values)-1]:
                if (last-first)*session.dt>=.5:
                    assert np.all(ready.fitted[first:last+1,k]==values[first])
                    if np.ptp(take.raw[first:last+1,1-k])>.001:
                        single_axis_holds+=1
                first=last+1
        assert single_axis_holds>0
        for a,b in spans:
            assert np.all(ready.take.raw[a:b+1]==take.raw[a])
            np.testing.assert_array_equal(ready.fitted[a:b+1],take.raw[a:b+1])
        ix=50001
        labels=[]
        for i in (ix,ix+1):
            panel.slider.setValue(i)
            labels.append(panel.readout.text().split(" s")[0])
        assert labels==["100.002","100.004"],labels
        key=panel.cache_key
        panel.send.click()
        tool=host.workbenches["waypoints"]
        assert tool.plan().points==ready.plan.points
        where=project.root/"motions"
        where.mkdir(exist_ok=True)
        existing=where/"旧路点.waypoints.json"
        existing.write_bytes(b"personal draft")
        assert not tool.save_path(existing) and existing.read_bytes()==b"personal draft"
        saved=where/"两分钟手柄路点.waypoints.json"
        assert tool.save_path(saved) and tool.open_path(saved)
        tool.export_btn.click()
        script=tool.last_export
        assert "KEYFRAMES" in script.read_text("utf8")
        tool.close()
        # Both an existing named script and the original recording must survive conversion.
        protected=project.root/"scripts/旧脚本.py"
        protected.write_bytes(b"# personal\n")
        try:
            export_teach(project,source,name=protected.name)
        except FileExistsError:
            pass
        else:
            raise AssertionError("覆盖了旧脚本")
        assert protected.read_bytes()==b"# personal\n"
        with script.open("a",encoding="utf8") as stream:
            stream.write("import json\nprint('HOLD_RESULT',json.dumps([arm.state()['time'],arm.pose()['pos']]))\n")
        editor=host.show_tool("editor")
        editor.open_path(script)
        editor.window().activateWindow()
        editor.code.setFocus()
        await_condition(editor.code.hasFocus,"编辑器无焦点")
        host.script_clock.setChecked(True)
        host.physics_timer.start()
        host.display_timer.start()
        rel=script.relative_to(project.root).as_posix()
        python=Path(sys.executable).with_name("python.exe")
        cli=subprocess.Popen([python,"-B","-X","utf8",ROOT/"main.py",project.root,"--no-render","--script",rel],
                             env=dict(os.environ,QT_QPA_PLATFORM="forbidden"),cwd=folder,stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE,creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            times.clear()
            QTest.keyClick(editor.code,C.Qt.Key_F5)
            await_condition(lambda:host.runner.active,"F5 未启动")
            await_condition(lambda:not host.runner.active,"两分钟 F5 没有完成",180)
            assert host.runner.last_result=="脚本完成",host.console.toPlainText()[-1100:]
            out,err=cli.communicate(timeout=45)
            assert cli.returncode==0,err.decode("utf8","replace")
        finally:
            if cli.poll() is None:
                cli.kill()
                cli.wait()
        def result(log):
            return json.loads(next(line.split("HOLD_RESULT ",1)[1] for line in log.splitlines() if "HOLD_RESULT [" in line))
        f5=result(host.console.toPlainText())
        terminal=result(out.decode("utf8"))
        assert f5==terminal and abs(f5[0]-ready.plan.points[-1][0])<1e-8,(f5,terminal)
        hold_samples=[[] for _ in spans]
        lead=round(ready.plan.points[0][0]/session.dt)
        with host.runner.last_record.open(encoding="utf8") as stream:
            for line in stream:
                row=json.loads(line)
                if row["event"]!="sample":
                    continue
                tick=round(row["t"]/session.dt)-lead
                for values,(a,b) in zip(hold_samples,spans):
                    if a<=tick<=b:
                        values.append([row["joints"][n]["target"] for n in take.model["drives"]])
        for values,(a,b) in zip(hold_samples,spans):
            assert len(values)>20 and np.all(np.ptp(values,axis=0)==0)
            np.testing.assert_allclose(values[0],take.raw[a],rtol=0,atol=1e-11)
        pulse=max(np.diff(times))
        assert pulse<2,pulse
        # Recreate a pre-option on-disk draft, with a real edit and the previous algorithm's signature.
        store=DraftStorage(project)
        state=store.read(key)
        state.pop("preserve_holds")
        frame=old.plan.points[1][1].copy()
        frame["J1"]+=.001
        state.update(changes=[[1,old.keys[1],frame]],signature=old.signature)
        store.write(key,state)
        fresh=MainWindow(Project.open(project.root))
        try:
            reopen=TeachExportDialog(fresh)
            reopen.load(source)
            await_condition(lambda:reopen.fit.preview is not None,"旧草稿未恢复")
            assert not reopen.fit.holds.isChecked() and reopen.fit.preview.plan.points[1][1]==frame
            reopen.reject()
        finally:
            fresh.close()
        assert sha256(source.read_bytes()).hexdigest()==original
        return dict(platform=app.platformName(),dt_s=session.dt,recorded_s=rec.summaries()[0]["end"],
                    source_commands=rec.summaries()[0]["changes"],recorded_steps=round(rec.summaries()[0]["end"]/session.dt),
                    extracted_steps=len(take.raw)-1,tail_step=take.tail,
                    protected_keys=len(ready.keys),previous_keys=len(old.keys),original_bytes=source.stat().st_size,
                    hold_s=[v[-1] for v in strokes if v[-1]],legacy_drift_deg=legacy,
                    protected_drift_deg=0.,f5_recorded_hold_samples=[len(v) for v in hold_samples],
                    held_axis_while_other_moved=single_axis_holds,
                    adjacent_cursor_s=labels,f5_time_s=f5[0],f5_and_cli_tip_m=f5[1],
                    f5_heartbeat_max_gap_s=pulse,prior_source_and_targets_preserved=True,old_draft_restored=True,
                    paused_simulation_restarted=True,new_log_after_reset=True,source="V2 软件摇杆，无实体手柄")
    finally:
        host.close()


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--report",type=Path)
    p.add_argument("--worker",type=Path)
    args=p.parse_args()
    if args.worker:
        try:
            data=exercise(args.worker)
        except Exception:
            data={"error":traceback.format_exc()}
        (args.worker/"results.json").write_text(json.dumps(data,ensure_ascii=False),"utf8")
    else:
        from checks.portable_gui_launcher import PrivateDesktop
        with TemporaryDirectory(prefix="长停顿示教 ") as tmp,PrivateDesktop() as desktop:
            folder=Path(tmp)
            env=dict(os.environ,ARMSTUDIO_SETTINGS_DIR=str(folder/"设置"),QT_QPA_PLATFORM="windows")
            desktop.start(Path(sys.executable).with_name("pythonw.exe"),["-B","-X","utf8",__file__,"--worker",folder],folder,env)
            for _ in range(6):
                if desktop.kernel.WaitForSingleObject(desktop.proc,45000)==0:
                    break
            data=json.loads((folder/"results.json").read_bytes())
            assert "error" not in data,data
        report=json.dumps(data,ensure_ascii=False,indent=2)
        if args.report:
            args.report.write_text(report+"\n","utf8")
        print(report)
