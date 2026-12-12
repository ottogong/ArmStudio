"""独立软件发布器驱动随包 V2 脚本，核对 F5、无窗口、回中、断流和关闭保持。"""
import argparse
import json
from math import radians
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic,sleep

ROOT=Path(__file__).resolve().parents[1]
HERE=Path(__file__).resolve()
sys.path.insert(0,str(ROOT))
sys.path.insert(0,str(HERE.parent))
CONSOLE=Path(sys.executable)
if CONSOLE.name.lower()=="pythonw.exe":
    CONSOLE=CONSOLE.with_name("python.exe")
from studio.gamepad_trace import feedback_path, read_feedback
from gamepad_f5 import read_mode,sender_mode,stop_sender

SCRIPT="scripts/04_live_gamepad.py"
LABEL="ArmStudio"
MODES=("cli","cli-record","f5","f5-command","edges")


def publisher(folder):
    from studio.gamepad_client import publish_available
    from studio.gamepad_exchange import Publisher
    generation=None
    while True:
        mode,token=read_mode(folder)
        if mode=="end":
            return
        if generation!=token:
            writer=Publisher(folder/"input/gamepad-state.json")
            generation=token
        if mode!="silent":
            axes={"LX":.72,"LY":-.55} if mode=="on" else {}
            publish_available(writer,axes,mode=="on")
        sleep(.032)


def expect(test,label,pump,timeout=7):
    end=monotonic()+timeout
    while monotonic()<end:
        try:
            ok=test()
        except (FileNotFoundError,PermissionError,ValueError):
            ok=None
        if ok:
            return ok
        pump(.015)
    raise AssertionError(label)


def edges(folder):
    from studio.control import Session
    from studio.example_workspace import copy_template
    from studio.gamepad_exchange import Publisher
    from studio.gamepad_input import GamepadInput
    from studio.gamepad_trace import LiveFeedback
    from studio.gamepad_client import publish_available
    from studio.scripting import execute_script
    p=copy_template(ROOT/"examples/V2_J1_J2/project.json",folder/"点动边界")
    path=p.root/"input/gamepad-state.json"
    writer=Publisher(path)
    rates={"LX":("J1",radians(25)),"LY":("J2",radians(20))}
    writer.publish({},False)
    if os.name=="nt":
        # The normal Python read handle prevents Windows replacement while open.
        seq=writer.seq
        with path.open("rb"):
            assert not publish_available(writer,{"LX":1},True)
        assert writer.seq==seq and publish_available(writer,{},False)
    with Session(p,render=False) as arm:
        other=LiveFeedback(path,LABEL,"先开的手柄面板")
        try:
            try:
                arm.begin_live_jog(path,rates,"V2",radians(2))
            except ValueError as exc:
                assert "外部程序回送" in str(exc)
            else:
                raise AssertionError("占用了其他接收器的回送文件")
        finally:
            other.close()
        arm.set_target("J1",radians(20))  # A new positive jog starts at the measured 30°, even with an old negative target.
        arm.begin_live_jog(path,rates,"V2",radians(2))
        pad=GamepadInput(path,axes=rates)
        def sample(axes,enable):
            source=writer.publish(axes,enable)
            return pad.read(),source
        def send(axes,enable):
            s,source=sample(axes,enable)
            return arm.update_live_jog(s,source,s.phase)
        send({},False)
        send({"LX":.7},True)
        sleep(.03)
        send({"LX":.7},True)
        assert arm.joints()["J1"]["target"]>arm.joints()["J1"]["value"]
        s,source=sample({"LX":.7},True)
        sleep(.27)
        phase,note=arm.update_live_jog(s,source,s.phase)
        assert phase=="off" and "过期" in note
        assert arm.joints()["J1"]["target"]==arm.joints()["J1"]["value"]
        arm.end_live_jog()
        for before_move in (True,False):
            arm.begin_live_jog(path,rates,"V2",radians(2))
            pad=GamepadInput(path,axes=rates)
            send({},False)
            if not before_move:
                send({"LX":.7},True)
                sleep(.03)
                send({"LX":.7},True)
            arm.set_target("J1",radians(59))
            chosen=arm.joints()["J1"]["target"]
            try:
                send({"LX":.7},True)
            except ValueError as exc:
                assert "其他控制" in str(exc)
            else:
                raise AssertionError("忽略了其他调用者的新指令")
            arm.end_live_jog()
            assert arm.joints()["J1"]["target"]==chosen
        arm.transmission({"payload_kg":.2})
        try:
            execute_script(p.root/SCRIPT,arm,p.root)
        except ValueError as exc:
            assert "附加载荷" in str(exc)
        else:
            raise AssertionError("带载时未提示")
        assert arm.transmission()["payload_kg"]==.2 and arm.clock==0
    return dict(mode="edges",delayed_sample_phase=phase,other_owner_target_rad=chosen,
                new_owner_before_and_after_activation_preserved=True,loaded_trial_refused_kg=.2,
                occupied_feedback_preserved=True,occupied_source_fresh_retry=(os.name=="nt"),
                first_jog_started_at_feedback=True)


def exercise(mode,folder):
    from studio.example_workspace import copy_template
    p=copy_template(ROOT/"examples/V2_J1_J2/project.json",folder/"个人裸臂")
    assert p.data["transmission"]["payload_kg"]==0 and SCRIPT in p.data["scripts"]
    source=p.root/"input/gamepad-state.json"
    if mode=="f5":
        (p.root/SCRIPT).unlink()  # Recreate a personal project saved before this example existed.
        p.data["scripts"].remove(SCRIPT)
        p.data["name"]="我的旧 V2 软件手柄实验"
        p.save()
        own=p.root/p.data["scripts"][0]
        personal=own.read_bytes()+b"\n# personal trial, keep this line\n"
        own.write_bytes(personal)
    sender_mode(p.root,"silent" if mode=="cli" else "on")
    sender=subprocess.Popen([CONSOLE,"-B","-X","utf8",str(HERE),"--sender",p.root],
                            creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
    cli=host=None
    started=monotonic()
    try:
        if mode.startswith("cli"):
            console=(folder/"输出.txt").open("w",encoding="utf8")
            cli=subprocess.Popen([CONSOLE,"-B","-X","utf8",ROOT/"main.py",p.root/"project.json",
                                  "--no-render","--script",SCRIPT,*(["--record"] if mode=="cli-record" else [])],
                                 cwd=folder,stdout=console,stderr=subprocess.STDOUT,
                                 creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
            pump=sleep
        else:
            from PySide6 import QtCore as C,QtWidgets as W
            from PySide6.QtTest import QTest
            from studio.ui import MainWindow
            host=MainWindow(p)
            host.show()
            if mode=="f5":
                from example_import import confirm,experiment
                dlg=experiment(host,"v2_j1_j2",SCRIPT)
                confirm(dlg,W.QMessageBox.StandardButton.Cancel)
                assert not (p.root/SCRIPT).exists() and SCRIPT not in p.data["scripts"]
                assert "0 kg" in confirm(dlg,"apply")
                assert SCRIPT in p.data["scripts"] and own.read_bytes()==personal
                assert (p.root/SCRIPT).read_bytes()==(ROOT/"examples/V2_J1_J2"/SCRIPT).read_bytes()
                assert not host.runner.active
                dlg.close()
            host.script_clock.setChecked(mode=="f5-command")
            editor=host.show_tool("editor")
            editor.open_path(p.root/SCRIPT)
            editor.activateWindow()
            editor.code.setFocus()
            QTest.qWait(150)
            QTest.keyClick(editor.code,C.Qt.Key_F5)
            pump=lambda t:QTest.qWait(round(t*1000))
            expect(lambda:host.runner.active,"F5 未启动",pump)
        def read():
            return read_feedback(source,LABEL)
        # Cold CLI/F5 startup loads the model before 04 can publish a controller heartbeat.
        # This checks the fresh feedback file in this run's private project. The individual
        # controller states below keep their original waits and the input's 250 ms watchdog.
        first_feedback=expect(read,"04 接收器启动后未发布新鲜反馈",pump,timeout=35)
        assert type(first_feedback["pid"]) is int and first_feedback["pid"]>0
        first_feedback_s=monotonic()-started
        def phase(want):
            def match():
                r=read()
                return r if r["phase"]==want else None
            return expect(match,want,pump)
        def values(r,k=0):
            return [r["joints"][n][k] for n in ("J1","J2")]
        def moved(old):
            def motion():
                r=read()
                a,b=values(r)
                return r if r["engaged"] and a>old[0]+.018 and b<old[1]-.010 else None
            return expect(motion,"两轴目标未向预期方向点动",pump)
        if mode=="cli":
            empty=phase("off")
            assert empty["source"] is None and "不存在" in empty["reason"]
            sender_mode(p.root,"on")
        initial=phase("neutral")
        assert initial["units"]=={"J1":"rad","J2":"rad"}
        start=values(initial)
        pump(.18)
        assert values(read())==start
        sender_mode(p.root,"center")
        ready=phase("ready")
        wall=monotonic()
        sender_mode(p.root,"on")
        active=moved(start)
        pump(.38)
        later=read()
        assert all(abs(t-v)<=radians(2.01) for t,v in later["joints"].values())
        assert later["joints"]["J1"][1]>start[0]+.004 and later["joints"]["J2"][1]<start[1]-.002
        scale=(later["sim_s"]-ready["sim_s"])/(monotonic()-wall)
        assert .5<scale<1.60, ("默认倍率下物理时钟与软件输入明显不同步",scale)
        sender_mode(p.root,"center")
        held=values(phase("ready"))
        pump(.18)
        assert values(read())==held
        sender_mode(p.root,"on")
        moved(held)
        sender_mode(p.root,"silent")
        off=phase("off")
        assert "过期" in off["reason"] or "心跳" in off["reason"], off
        stopped=values(off)
        sender_mode(p.root,"on","2")
        reconnect=phase("neutral")
        assert reconnect["source"]["session"]!=active["source"]["session"]
        pump(.18)
        assert values(read())==stopped
        sender_mode(p.root,"center","2")
        phase("ready")
        sender_mode(p.root,"on","2")
        moved(stopped)
        if mode=="cli-record":
            sender_mode(p.root,"silent","2")
            phase("off")
            demo=subprocess.run([CONSOLE,"-B","-X","utf8","-m","studio.gamepad_client",
                                 str(source),"--jog","--seconds","4","--receiver",LABEL],
                                cwd=ROOT,capture_output=True,encoding="utf8",timeout=10,check=True,
                                creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
            assert "active 接管=True 使能生效=True" in demo.stdout and " rad" in demo.stdout,demo.stdout
            sender_mode(p.root,"on","3")
            neutral=phase("neutral")
            sender_mode(p.root,"center","3")
            phase("ready")
            sender_mode(p.root,"on","3")
            moved(values(neutral))
        if cli is not None:
            assert cli.wait(timeout=34)==0
            console.close()
            text=(folder/"输出.txt").read_text("utf8")
            assert "off" in text and "ready" in text and "active" in text
            assert monotonic()-started>=29.9
            if mode=="cli-record":
                assert "RUN_RECORD=" in text and any((p.root/"runs").glob("*.jsonl"))
            final=json.loads(feedback_path(source,LABEL).read_bytes())
            assert final["phase"]=="closed" and not final["engaged"]
            error=max(abs(t-v) for t,v in final["joints"].values())
            assert error<1e-12,error
        else:
            editor.activateWindow()
            editor.code.setFocus()
            QTest.keyClick(editor.code,C.Qt.Key_F5,C.Qt.KeyboardModifier.ShiftModifier)
            expect(lambda:not host.runner.active,"Shift+F5 未中止",pump)
            joint=host.session.joints()
            error=max(abs(joint[n]["target"]-joint[n]["value"]) for n in ("J1","J2"))
            assert error<1e-12,error
            saved=[joint[n]["target"] for n in ("J1","J2")]
            host.session.start()
            host.session.advance(80)
            assert [host.session.joints()[n]["target"] for n in ("J1","J2")]==saved
            final=json.loads(feedback_path(source,LABEL).read_bytes())
            assert final["phase"]=="closed" and not final["engaged"] and values(final)==saved
        return dict(mode=mode,source="armstudio.gamepad/v1 软件独立进程",payload_kg=0,units=initial["units"],
                    start_target_rad=start,moving_target_rad=values(later),moving_feedback_rad=values(later,1),
                    sim_s_per_wall_s=round(scale,3),release_hold_rad=held,loss_hold_rad=stopped,
                    reconnected_session_changed=True,reconnect_required_neutral=True,
                    end_target_feedback_error_rad=error,final_feedback=final["phase"],
                    wall_s_including_startup=round(monotonic()-started,2),
                    first_receiver_feedback_s=round(first_feedback_s,3),receiver_pid=first_feedback["pid"],
                    old_project_menu_import=(mode=="f5"),stock_gamepad_client=(mode=="cli-record"),
                    started_without_input=(mode=="cli"))
    except AssertionError as exc:
        detail=(folder/"输出.txt").read_text("utf8",errors="replace") if cli else host.console.toPlainText()
        raise AssertionError(f"{exc}\n{detail[-1800:]}") from exc
    finally:
        if host is not None:
            host.close()
        if cli is not None:
            if cli.poll() is None:
                # Windows venv 可能在启动器后有另一个 Python。让 30 s 试验自行释放回送锁。
                try:
                    cli.wait(timeout=35)
                except subprocess.TimeoutExpired:
                    if os.name=="nt":
                        subprocess.run(["taskkill","/pid",str(cli.pid),"/t","/f"],check=True)
                    else:
                        cli.kill()
                    cli.wait(5)
            console.close()
        stop_sender(p.root,sender)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sender",type=Path)
    parser.add_argument("--mode",choices=MODES)
    parser.add_argument("--report",type=Path)
    args=parser.parse_args()
    if args.sender:
        publisher(args.sender)
    else:
        reports=[]
        with TemporaryDirectory(prefix="V2 手柄 ") as temp:
            os.environ["ARMSTUDIO_SETTINGS_DIR"]=str(Path(temp)/"设置")
            os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
            requested=(args.mode,) if args.mode else MODES
            if any(mode.startswith("f5") for mode in requested):
                from PySide6.QtWidgets import QApplication
                app=QApplication([])
                app.setQuitOnLastWindowClosed(False)
            for mode in requested:
                folder=Path(temp)/mode
                folder.mkdir()
                reports.append(edges(folder) if mode=="edges" else exercise(mode,folder))
        if args.report:
            args.report.parent.mkdir(parents=True,exist_ok=True)
            args.report.write_text(json.dumps(reports,ensure_ascii=False,indent=2)+"\n",encoding="utf8")
        print(json.dumps(reports,ensure_ascii=True))
