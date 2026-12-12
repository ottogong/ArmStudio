"""Ordinary Qt/SDL receivers and a separate stdlib publisher/feedback reader. No Pocket3."""
import argparse
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.gamepad_exchange import Publisher
from studio.gamepad_trace import LiveFeedback, RECEIVERS, feedback_path, read_feedback


def legacy(root, folder, source):
    import pygame
    def events():
        while not pygame.display.get_init() or not pygame.display.get_surface():
            sleep(.015)
        for marker, event, key in (("ARM",pygame.WINDOWFOCUSGAINED,None),("ARM",pygame.KEYDOWN,pygame.K_F6),
                                  ("BLUR",pygame.WINDOWFOCUSLOST,None),("FOCUS",pygame.WINDOWFOCUSGAINED,None),
                                  ("ARM2",pygame.KEYDOWN,pygame.K_F6),("CLIENT",pygame.KEYDOWN,pygame.K_F6),
                                  ("STOP",pygame.QUIT,None)):
            while not (folder/marker).is_file():
                sleep(.01)
            pygame.event.post(pygame.event.Event(event, {} if key is None else {"key":key}))
    Thread(target=events,daemon=True).start()
    os.chdir(root)
    sys.path.insert(0,str(root))
    sys.argv = [str(root/"main.py"),"--three","--gamepad-json",str(source),"--gamepad-feedback"]
    runpy.run_path(sys.argv[0],run_name="__main__")


def qt(folder, source):
    from PySide6 import QtCore as C,QtWidgets as W
    from studio.project import Project
    from studio.ui import MainWindow
    app=W.QApplication([])
    host=MainWindow(Project.open(ROOT/"examples/V1_B125"))
    host.show_tool("gamepad")
    pad=host.workbenches["gamepad"]
    pad.select_replay(source)
    pad.reply_toggle.click()
    assert pad.reply, pad.status.text()
    seen=set()
    def inspect():
        for name in ("ARM","BLUR","QT_REARM","ARM2","CLIENT","STOP"):
            if name in seen or not (folder/name).exists():
                continue
            seen.add(name)
            if name in ("ARM","QT_REARM","ARM2","CLIENT"):
                pad.start_button.click()
                print(name, pad.jog.phase, pad.status.text(),flush=True)
            elif name=="BLUR":
                app.sendEvent(pad,C.QEvent(C.QEvent.WindowDeactivate))
            else:
                pad.close()
                host.close()
                app.quit()
    timer=C.QTimer(interval=17)
    timer.timeout.connect(inspect)
    timer.start()
    app.exec()


def run(old,folder):
    source=folder/"同一手柄.json"
    writer=Publisher(source)
    writer.publish({},False)
    last_publish=monotonic()
    processes=[]
    def wait_rows(predicate,axes=None,enable=False,publish=True):
        nonlocal last_publish
        deadline=monotonic()+9
        rows={}
        while monotonic()<deadline:
            for p in processes:
                if p.poll() is not None:
                    raise RuntimeError(f"接收端提前退出 {p.returncode}")
            if publish and monotonic()-last_publish >= .025:
                writer.publish(axes or {},enable)
                last_publish=monotonic()
            try:
                rows={r:read_feedback(source,r) for r in RECEIVERS}
            except ValueError:
                pass
            else:
                if predicate(rows):
                    return rows
            sleep(.02)
        raise AssertionError(rows)
    def phase(rows,name):
        return all(row["phase"]==name for row in rows.values())
    cmd=[str(Path(__file__).resolve()),"--old",str(old),"--folder",str(folder)]
    try:
        for name,exe in (("2d",old/".venv/Scripts/python.exe"),("3d",Path(sys.executable))):
            processes.append(subprocess.Popen([str(exe),*cmd,"--worker",name],
              env={**os.environ,"QT_QPA_PLATFORM":"offscreen","SDL_VIDEODRIVER":"dummy","PYTHONUTF8":"1"}))
        off=wait_rows(lambda rows: phase(rows,"off"))
        assert all(row["source"] is None and not row["enabled"] for row in off.values())
        (folder/"ARM").touch()
        ready=wait_rows(lambda rows: phase(rows,"ready"))
        assert all(row["source"]["session"]==writer.session and not row["engaged"] for row in ready.values())
        moving=wait_rows(lambda rows: phase(rows,"active") and all(abs(r["joints"]["J1"][0])>threshold for
                         r,threshold in zip(rows.values(),(.022,1.0))),{"LX":.72,"LY":-.57},True)
        assert moving["ArmStudio"]["units"]=={"J1":"rad","J2":"rad"}
        assert moving["block_sandbox"]["units"]=={"J1":"deg","J2":"deg"}
        assert all(r["source"]["session"]==writer.session and r["source"]["enable"] and r["engaged"]
                   and r["joints"]["J1"][0]>0 and r["joints"]["J2"][0]<0 for r in moving.values())
        (folder/"BLUR").touch()
        blurred=wait_rows(lambda rows:rows["ArmStudio"]["phase"]=="off" and rows["block_sandbox"]["phase"]=="paused",
                          {"LX":.72},True)
        assert all(not r["engaged"] for r in blurred.values())
        (folder/"FOCUS").touch()
        wait_rows(lambda rows:rows["block_sandbox"]["phase"]=="neutral" and not rows["ArmStudio"]["enabled"],
                  {"LX":.72},True)
        wait_rows(lambda rows:rows["block_sandbox"]["phase"]=="ready")
        (folder/"QT_REARM").touch()
        wait_rows(lambda rows:phase(rows,"ready"))
        wait_rows(lambda rows:phase(rows,"active"),{"LX":.72},True)
        last=writer.seq
        expired=wait_rows(lambda rows:phase(rows,"off"),publish=False)
        assert all(0<r["source"]["seq"]<=last and not r["engaged"] and not r["enabled"] for r in expired.values())
        previous={n:r["source"]["seq"] for n,r in expired.items()}
        writer=Publisher(source)
        stopped=wait_rows(lambda rows: all(r["phase"]=="off" and r["source"]["seq"]==previous[n] for n,r in rows.items()),
                          {"LX":-.8},True)
        assert all(r["source"]["session"]!=writer.session for r in stopped.values())
        (folder/"ARM2").touch()
        wait_rows(lambda rows:phase(rows,"neutral"),{"LX":-.8},True)
        wait_rows(lambda rows:phase(rows,"ready"))
        wait_rows(lambda rows:phase(rows,"active"),{"LX":-.8},True)
        last_session=writer.session
        writer=Publisher(source)
        changed=wait_rows(lambda rows:phase(rows,"off"),{"LX":.8},True)
        assert all(r["source"]["session"]==last_session for r in changed.values())
        with subprocess.Popen([str(old/".venv/Scripts/python.exe"),str(ROOT/"studio/gamepad_client.py"),str(source),
                               "--seconds","2.8","--jog"],stdout=subprocess.PIPE,stderr=subprocess.STDOUT,
                              env={**os.environ,"PYTHONIOENCODING":"utf-8"}) as cli:
            end=monotonic()+4
            while json.loads(source.read_bytes())["session"]==writer.session:
                if cli.poll() is not None or monotonic()>end:
                    raise AssertionError("独立示例未开始发布")
                sleep(.015)
            (folder/"CLIENT").touch()
            wait_rows(lambda rows:phase(rows,"ready"),publish=False)
            demonstration=wait_rows(lambda rows:phase(rows,"active"),publish=False)
            output=cli.communicate(timeout=6)[0].decode("utf8")
            assert cli.returncode==0 and all(f"{n} active" in output for n in RECEIVERS),output
        (folder/"STOP").touch()
        for proc in processes:
            assert proc.wait(12)==0
        closed={n:read_feedback(source,n,max_age_ns=15_000_000_000) for n in RECEIVERS}
        assert phase(closed,"closed") and all(not r["engaged"] for r in closed.values())
        assert json.loads(source.read_bytes())["schema"]=="armstudio.gamepad/v1"
        return dict(gui="Qt offscreen / SDL dummy + focus and F6 events, normal receivers",
                    initial_off=True,accepted=ready,moving=moving,focus_lost=blurred,stale_release=expired,
                    switched_while_off=stopped, active_source_change=changed, demo_client=demonstration,
                    closed=closed,input_preserved=True)
    finally:
        (folder/"STOP").touch(exist_ok=True)
        for proc in processes:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(10)


def ownership(folder):
    source=folder/"另一个输入.json"
    first=LiveFeedback(source,"ArmStudio","test")
    try:
        try:
            conflict=LiveFeedback(source,"ArmStudio","test")
        except OSError:
            pass
        else:
            conflict.close()
            raise AssertionError("同一接收端重复写入")
    finally:
        first.close()
    path=feedback_path(source,"ArmStudio")
    path.write_text('{"user_note":"应保留"}',encoding="utf8")
    try:
        LiveFeedback(source,"ArmStudio","test")
    except ValueError:
        assert json.loads(path.read_bytes())=={"user_note":"应保留"}
    else:
        raise AssertionError("回送文件占用保护")


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--old",type=Path,default=ROOT.parent/"状态机/block_sandbox")
    parser.add_argument("--folder",type=Path)
    parser.add_argument("--worker",choices=("2d","3d"))
    args=parser.parse_args()
    if args.worker:
        src=args.folder/"同一手柄.json"
        legacy(args.old,args.folder,src) if args.worker=="2d" else qt(args.folder,src)
    else:
        with TemporaryDirectory(prefix="手柄 读回 ") as tmp:
            ownership(Path(tmp))
            result=run(args.old,Path(tmp))
        path=ROOT/"evidence/gamepad-feedback.json"
        path.write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n",encoding="utf8")
        print("PASS",[(n,v["joints"]) for n,v in result["moving"].items()])
