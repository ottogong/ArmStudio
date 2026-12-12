"""独立进程实测正常发布时读端忙、相邻发布有空档、V1 F5 超龄 RPC 与再次回中。"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic,sleep
import traceback

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from checks.gamepad_f5 import read_mode,sender_mode,stop_sender
from studio.gamepad_exchange import Publisher,SnapshotReader,snapshot_time_ns


def publish(folder):
    writer=Publisher(folder/"input/gamepad-state.json")
    once=None
    with (folder/"publish.jsonl").open("x",encoding="utf8",buffering=1) as audit:
        while True:
            mode,token=read_mode(folder)
            if mode=="end":
                return
            enabled=mode=="on"
            if mode!="silent" and (mode!="one" or once!=token):
                sample=writer.publish({"LX":.78,"LY":-.4} if enabled else {},enabled)
                audit.write(json.dumps([sample.seq,sample.mono_ns])+"\n")
                if mode=="one":
                    once=token
            sleep(.025)


def exercise(folder):
    from PySide6 import QtCore as C,QtWidgets as W
    from PySide6.QtTest import QTest
    from checks.desktop import await_condition
    from studio.project import Project
    from studio.ui import MainWindow
    app=W.QApplication([])
    project=Project.open(ROOT/"examples/V1_B125").save_as(folder/"V1 心跳间隔")
    host=MainWindow(project)
    host.show()
    src=project.root/"input/gamepad-state.json"
    audit=project.root/"publish.jsonl"
    sender_mode(project.root,"silent")
    sender=subprocess.Popen([Path(sys.executable).with_name("python.exe"),"-B","-X","utf8",__file__,"--sender",project.root],
                            creationflags=subprocess.CREATE_NO_WINDOW)
    def condition(ok,reason):
        try:
            await_condition(ok,reason,8)
        except AssertionError as exc:
            raise AssertionError(reason+" · "+host.console.toPlainText()[-1200:]) from exc
    def traffic():
        return dict(json.loads(row) for row in audit.read_text("utf8").splitlines() if row)
    try:
        # One adjacent source frame really is late.
        condition(audit.exists,"发布器未开始")
        sender_mode(project.root,"one")
        def published(check):
            deadline=monotonic()+3
            while not check():
                assert monotonic()<deadline,"采集端未更新"
                sleep(.005)
        published(src.exists)
        reader=SnapshotReader(src)
        first=reader.read()
        start=snapshot_time_ns()
        sleep(.43)
        sender_mode(project.root,"one","2")
        published(lambda:len(traffic())==2)
        try:
            reader.read()
        except ValueError as exc:
            adjacent=str(exc)
        else:
            raise AssertionError("未停用相邻时标超过 250 ms 的帧")
        sequence=traffic()
        source_gap=(sequence[first.seq+1]-first.mono_ns)/1e6
        assert source_gap>250 and "相邻" in adjacent
        adjacent_read_ms=(snapshot_time_ns()-start)/1e6
        # Now the producer stays healthy through an actual delayed F5 host dispatch.
        sender_mode(project.root,"center")
        editor=host.show_tool("editor")
        editor.open_path(project.root/"scripts/04_live_gamepad.py")
        def start_f5():
            editor.output.clear()
            editor.window().activateWindow()
            editor.code.setFocus()
            condition(editor.code.hasFocus,"编辑器没有焦点")
            QTest.qWait(35)
            QTest.keyClick(editor.code,C.Qt.Key_F5)
            condition(lambda:host.runner.active,"F5 未开始")
        old=host.runner._dispatch
        stall={}
        loss={}
        silence=False
        receipts=[]
        update=host.session.update_live_jog
        def watch_update(sample,source,note):
            phase,detail=update(sample,source,note)
            if phase=="ready":
                receipts.append(monotonic())
            if silence and phase=="off":
                j=host.session.joints()["J1"]
                loss.update(feedback_rad=j["value"],target_after_rad=j["target"],reason=detail)
            return phase,detail
        host.session.update_live_jog=watch_update
        def delayed(name,args):
            joint=host.session.joints()["J1"]
            candidate=name=="update_live_jog" and args[0] is not None and args[0].phase=="active" and args[0].dt>0
            if stall or not candidate or joint["target"]<=.012:
                return old(name,args)
            probe=SnapshotReader(src)
            before=probe.read()
            t=host.session.clock
            sampled=args[0].mono_ns
            sleep(.45)  # No Qt events or physics are processed during this blocked host call.
            after=SnapshotReader(src).read()
            end=snapshot_time_ns()
            try:
                probe.read()
            except ValueError as exc:
                observation=str(exc)
                assert "帧未观察" in observation and "无法核实" in observation,observation
            else:
                raise AssertionError("跨越未观察心跳时仍接受运动")
            result=old(name,args)
            actual=host.session.joints()["J1"]
            assert host.session.clock==t and actual["value"]==joint["value"]
            stall.update(call=name,seq_before=before.seq,seq_after=after.seq,
                         simulated_time_s=t,latest_age_ms=(end-after.mono_ns)/1e6,
                         observation_diagnostic=observation,
                         delayed_sample_age_ms=(end-sampled)/1e6,
                         target_before_rad=joint["target"],feedback_rad=joint["value"],target_after_rad=actual["target"])
            return result
        host.runner._dispatch=delayed
        start_f5()
        condition(lambda:"ready" in editor.output.toPlainText(),"V1 没有回中")
        sender_mode(project.root,"on")
        condition(lambda:bool(stall),"未捕获运动中的 RPC")
        condition(lambda:not host.runner.active,"忙窗口后 V1 没有退出")
        rows=traffic()
        stamps=[rows[i] for i in range(stall["seq_before"],stall["seq_after"]+1)]
        source_max=max(b-a for a,b in zip(stamps,stamps[1:]))/1e6
        assert len(stamps)>5 and source_max<250 and stall["latest_age_ms"]<250
        stall["max_adjacent_source_gap_ms"]=source_max
        stall["stop_output"]=editor.output.toPlainText().splitlines()[-4:]
        def targets():
            return [host.session.joints()[n]["target"] for n in ("J1","J2")]
        held=targets()
        QTest.qWait(180)
        assert targets()==held
        assert stall["target_after_rad"]==stall["feedback_rad"],stall
        assert stall["delayed_sample_age_ms"]>250 and "250 ms" in editor.output.toPlainText()
        start_f5()
        condition(lambda:"neutral" in editor.output.toPlainText(),"再次 F5 没有要求中立")
        QTest.qWait(140)
        assert targets()==held
        sender_mode(project.root,"center")
        condition(lambda:"ready" in editor.output.toPlainText(),"再次回中未生效")
        host._set_live_speed(.25)
        receipts.clear()
        start_wall,start_sim=monotonic(),host.session.clock
        condition(lambda:monotonic()-start_wall>=.85,"慢放测量未结束")
        wall=monotonic()-start_wall
        simulated=host.session.clock-start_sim
        assert host.runner.active and .10<simulated/wall<.45 and len(receipts)>=8,(simulated,wall,receipts)
        slow=dict(wall_s=wall,sim_s=simulated,ready_updates=len(receipts))
        sender_mode(project.root,"on")
        condition(lambda:targets()[0]>held[0]+.015,"新输入未恢复")
        silence=True
        sender_mode(project.root,"silent")
        condition(lambda:not host.runner.active,"真正停发没有停止")
        assert "过期" in editor.output.toPlainText()
        assert loss and loss["feedback_rad"]==loss["target_after_rad"],loss
        final=targets()
        QTest.qWait(150)
        assert targets()==final
        return dict(platform=app.platformName(),source="独立软件发布器",adjacent_error=adjacent,
                    adjacent_source_ms=source_gap,adjacent_read_ms=adjacent_read_ms,
                    busy_window=stall,stop_then_explicit_f5_and_neutral=True,
                    no_more_publications=loss,
                    quarter_speed=slow,
                    source_silent_output=editor.output.toPlainText().splitlines()[-4:])
    finally:
        stop_sender(project.root,sender)
        if host.runner.active:
            host.runner.stop()
        host.close()


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sender",type=Path)
    parser.add_argument("--worker",type=Path)
    parser.add_argument("--report",type=Path)
    args=parser.parse_args()
    if args.sender:
        publish(args.sender)
    elif args.worker:
        try:
            data=exercise(args.worker)
        except BaseException:
            data={"error":traceback.format_exc()}
        (args.worker/"results.json").write_text(json.dumps(data,ensure_ascii=False),"utf8")
    else:
        from checks.portable_gui_launcher import PrivateDesktop
        with TemporaryDirectory(prefix="手柄时标 ") as tmp,PrivateDesktop() as desktop:
            folder=Path(tmp)
            env=dict(os.environ,ARMSTUDIO_SETTINGS_DIR=str(folder/"设置"),QT_QPA_PLATFORM="windows")
            # pythonw on a private desktop has no visible stderr. Keep startup/import failures.
            boot=("import runpy,sys;sys.stdout=sys.stderr=open(sys.argv.pop(1),'w',encoding='utf8',buffering=1);"
                  "del sys.argv[0];runpy.run_path(sys.argv[0],run_name='__main__')")
            log=folder/"worker.log"
            run=["-B","-X","utf8","-c",boot,log,__file__,"--worker",folder]
            desktop.start(Path(sys.executable).with_name("pythonw.exe"),run,folder,env)
            assert desktop.kernel.WaitForSingleObject(desktop.proc,45000)==0
            assert (folder/"results.json").exists(),log.read_text("utf8") if log.is_file() else "工作进程没有留下日志"
            data=json.loads((folder/"results.json").read_bytes())
            assert "error" not in data,data
        result=json.dumps(data,ensure_ascii=False,indent=2)
        if args.report:
            args.report.write_text(result+"\n","utf8")
        print(result)
