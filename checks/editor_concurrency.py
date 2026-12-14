"""两个独立 Windows 工作台在同一个临时项目保存和运行；使用私有桌面。"""
import argparse
from contextlib import nullcontext
import ctypes
from ctypes import wintypes as wt
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import traceback
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from studio.project import Project, atomic_write


def put(path, data):
    atomic_write(path, json.dumps(data, ensure_ascii=False).encode("utf8"))


def read(path):
    return json.loads(path.read_bytes())


def worker(root, label):
    from PySide6 import QtCore as C, QtWidgets as W
    from PySide6.QtTest import QTest
    from studio.ui import MainWindow
    W.QApplication.setAttribute(C.Qt.ApplicationAttribute.AA_DontUseNativeDialogs)
    app=W.QApplication([])
    app.setQuitOnLastWindowClosed(False)
    project=Project.open(root/"工程")
    host=MainWindow(project)
    host.show()
    editor=host.show_tool("editor")
    source=project.root/"scripts/并行.py"
    editor.open_path(source)
    area=root/label
    user=ctypes.WinDLL("user32")
    user.GetThreadDesktop.restype=wt.HANDLE
    desktop=ctypes.create_unicode_buffer(256)
    assert user.GetUserObjectInformationW(wt.HANDLE(user.GetThreadDesktop(ctypes.windll.kernel32.GetCurrentThreadId())),
                                         2,desktop,ctypes.sizeof(desktop),None)
    put(area/"ready",dict(pid=os.getpid(),desktop=desktop.value,qt=app.platformName()))
    requests=C.QTimer()
    counter=0
    def execute():
        nonlocal counter
        req=area/f"{counter}.in"
        if not req.exists():
            return
        ident=counter
        counter+=1
        requests.stop()
        try:
            task=read(req)
            op=task["op"]
            prompts=[]
            selected=[]
            def respond():
                popup=app.activeModalWidget()
                if isinstance(popup,W.QFileDialog) and task.get("real_picker") and not selected:
                    selected.append(True)
                    popup.selectFile(str(project.root/task["path"]))
                    C.QTimer.singleShot(0,popup.accept)
                elif isinstance(popup,W.QMessageBox):
                    prompts.append([popup.windowTitle(),popup.text()])
                    if "during_prompt" in task:
                        source.write_text(task["during_prompt"],encoding="utf8")
                    button=popup.button(W.QMessageBox.StandardButton[task.get("answer","No")])
                    if button is None:
                        button=popup.defaultButton()
                    if button is not None:
                        button.click()
            answers=C.QTimer()
            answers.setInterval(15)
            answers.timeout.connect(respond)
            answers.start()
            before_runs=tuple((project.root/"runs").glob("*.jsonl"))
            if op=="open":
                editor.open_path(project.root/task["rel"])
            if op=="new":
                # 多标签下新建会保留旧稿。这里需要明确丢弃上一轮冲突留下的草稿。
                if task.get("answer")=="Discard" and hasattr(editor,"tabs") and editor.code.document().isModified():
                    editor.tabs.close_page(editor.tabs.currentIndex())
                editor.new()
            if "text" in task:
                editor.code.selectAll()
                editor.code.insertPlainText(task["text"])
            def choose(*_args,**_kwargs):
                if "arrival" in task:
                    (project.root/task["path"]).write_text(task["arrival"],encoding="utf8")
                return str(project.root/task["path"]), ""
            if "gate" in task:
                (area/"at_gate").touch()
                limit=monotonic()+8
                while not (root/task["gate"]).exists() and monotonic()<limit:
                    sleep(.005)
            picker=nullcontext() if task.get("real_picker") else patch.object(W.QFileDialog,"getSaveFileName",side_effect=choose)
            with picker:
                if op=="save":
                    editor.actions["save"].trigger()
                elif op=="save_project":
                    host._guard(host.save_project)()
                elif op=="f5":
                    editor.show()
                    editor.raise_()
                    editor.activateWindow()
                    editor.code.setFocus()
                    QTest.qWait(60)
                    QTest.keyClick(editor.code,C.Qt.Key_F5)
                    limit=monotonic()+6
                    while host.runner.active and monotonic()<limit:
                        QTest.qWait(15)
            answers.stop()
            editor.drafts.flush()
            put(area/f"{ident}.out",dict(text=editor.code.toPlainText(),dirty=editor.code.document().isModified(),
                path=editor.path.name if editor.path else None, draft=editor.drafts.store.path.is_file(),
                prompts=prompts, file_dialog=bool(selected), output=editor.output.toPlainText()[-1800:],
                host_status=host.statusBar().currentMessage(),
                new_runs=len(tuple((project.root/"runs").glob("*.jsonl")))-len(before_runs)))
            if op=="exit":
                editor.code.document().setModified(False)
                host.close()
                C.QTimer.singleShot(0,app.quit)
        except Exception:
            put(area/f"{ident}.out",dict(error=traceback.format_exc()))
        finally:
            requests.start(15)
    requests.timeout.connect(execute)
    requests.start(15)
    app.exec()


def scenario(folder, baseline):
    from portable_gui_launcher import PrivateDesktop
    project=Project.open(ROOT/"examples/Arm500_R2").save_as(folder/"工程")
    src=project.root/"scripts/并行.py"
    def program(label):
        return f'print("{label}")\n'
    src.write_text(program("original"),encoding="utf8")
    project.data["scripts"].append("scripts/并行.py")
    project.save()
    # 公开模板不附带开发机的仿真快照，在临时工程内生成同类测试文件。
    if not any(project.root.rglob("*.armstate")):
        from studio import checkpoint
        from studio.control import Session
        with Session(project, render=False) as session:
            checkpoint.save(session, project.root/"checkpoints"/"保存前.armstate")
    protected={p:sha256(p.read_bytes()).hexdigest() for p in project.root.rglob("*")
               if p.suffix==".armstate" or p.name.endswith(".waypoints.json")}
    assert any(p.suffix==".armstate" for p in protected) and any(p.name.endswith(".waypoints.json") for p in protected)
    refs=list(project.data["scripts"])
    processes=[]
    with PrivateDesktop() as desk:
        for name in ("A","B"):
            (folder/name).mkdir()
            env=dict(os.environ,ARMSTUDIO_SETTINGS_DIR=str(folder/name/"设置"),QT_QPA_PLATFORM="windows")
            desk.start(Path(sys.executable).with_name("pythonw.exe"),["-B","-X","utf8",Path(__file__).resolve(),
                       "--worker",name,"--root",folder],folder,env)
            processes.append(desk.proc)
            desk.proc=None
        counts={"A":0,"B":0}
        def wait(file):
            until=monotonic()+20
            while not file.exists():
                assert all(desk.kernel.WaitForSingleObject(h,0)!=0 for h in processes), f"子进程早退 {file.name}"
                if monotonic()>until:
                    raise TimeoutError(str(file))
                sleep(.012)
        def send(name,op,**fields):
            i=counts[name]
            counts[name]+=1
            put(folder/name/f"{i}.in",dict(op=op,**fields))
            return folder/name/f"{i}.out"
        def collect(path):
            wait(path)
            result=read(path)
            assert "error" not in result,result
            return result
        def do(name,op,**fields):
            return collect(send(name,op,**fields))
        try:
            report={}
            for n in counts:
                wait(folder/n/"ready")
            ready=[read(folder/n/"ready") for n in counts]
            assert all(r["desktop"]==desk.name and r["qt"]=="windows" for r in ready)
            assert ready[0]["pid"]!=ready[1]["pid"]
            report.update(desktop="Win32 private desktop",independent_processes=2)
            assert not do("A","save",text=program("writer-A"))["prompts"]
            clean=do("B","f5")
            assert clean["prompts"] and not clean["dirty"] and clean["new_runs"]==0
            assert clean["text"]==program("original") and src.read_text("utf8")==program("writer-A")
            report["stale_clean_buffer_F5_declined"]=True
            b=do("B","f5",text=program("writer-B"))
            assert b["prompts"] and b["text"]==program("writer-B") and b["draft"] and b["dirty"]
            assert b["new_runs"]==0 and src.read_text("utf8")==program("writer-A")
            report["declined_stale_F5_preserved_disk_draft_no_run"]=True
            same=do("B","f5",text=program("writer-A"))
            report["identical_contents_prompts"]=len(same["prompts"])
            report["identical_contents_ran"]=same["new_runs"]==1 and "writer-A" in same["output"]
            if not baseline:
                assert report["identical_contents_prompts"]==0 and report["identical_contents_ran"],same
            src.write_text(program("earlier external edit"),encoding="utf8")
            changed=do("B","f5",text=program("local after confirmation"),answer="Yes",
                       during_prompt=program("newer external edit"))
            report["changed_again_while_confirming"]={
                "disk":src.read_text("utf8").strip(),"dirty":changed["dirty"],"new_runs":changed["new_runs"]}
            if not baseline:
                assert src.read_text("utf8")==program("newer external edit") and changed["dirty"] and not changed["new_runs"]
                consent=do("B","f5",text=program("confirmed local code"),answer="Yes")
                assert len(consent["prompts"])==1 and consent["new_runs"]==1 and not consent["dirty"]
                assert src.read_text("utf8")==program("confirmed local code") and "confirmed local code" in consent["output"]
                report["explicit_overwrite_ran_confirmed_source"]=True
            src.write_text(program("writer-A"),encoding="utf8")
            moved=src.with_name("外部改名.py")
            src.rename(moved)
            b=do("B","save",text=program("after-rename"))
            assert b["prompts"] and b["draft"] and not src.exists() and moved.read_text("utf8")==program("writer-A")
            report["rename_declined_preserved_moved_file_and_draft"]=True
            moved.unlink()
            b=do("B","f5")
            assert b["prompts"] and b["draft"] and not src.exists() and b["new_runs"]==0
            report["delete_declined_did_not_recreate_or_run"]=True
            src.write_text(program("writer-A"),encoding="utf8")
            do("B","new",answer="Discard")
            if not baseline:
                existing="scripts/已有.py"
                (project.root/existing).write_text(program("existing file"),encoding="utf8")
                same_name=do("B","save",text=program("my unsaved work"),path=existing,real_picker=True)
                assert same_name["file_dialog"] and len(same_name["prompts"])==1 and same_name["draft"]
                assert same_name["path"] is None and (project.root/existing).read_text("utf8")==program("existing file")
                report["real_qt_save_picker_existing_filename_declined"]=True
            dest="scripts/后来者.py"
            b=do("B","save",text=program("untitled"),path=dest,arrival=program("arrived-before-write"))
            report["untitled_new_destination_appeared"]={
                "disk":(project.root/dest).read_text("utf8").strip(),"draft":b["draft"],"prompts":len(b["prompts"])}
            if not baseline:
                assert b["prompts"] and b["draft"] and b["path"] is None and b["text"]==program("untitled"),b
                assert (project.root/dest).read_text("utf8")==program("arrived-before-write")
            do("B","new",answer="Discard")
            do("A","new",answer="Discard")
            manifest=project.root/"project.json"
            external=read(manifest)
            original_physics=external["physics_source"]
            external["physics_source"]="外部维护的实测资料"
            put(manifest,external)
            pending=[]
            for name in counts:
                pending.append(send(name,"save",text=program("file-"+name),path=f"scripts/新增{name}.py",gate="go"))
            for name in counts:
                wait(folder/name/"at_gate")
            (folder/"go").touch()
            for path in pending:
                result=collect(path)
                assert not result["prompts"],result
            added=sorted(set(read(project.root/"project.json")["scripts"])-set(refs))
            report["simultaneous_added_refs"]=added
            report["registration_kept_external_metadata"]=read(manifest)["physics_source"]==external["physics_source"]
            refused=do("A","save_project")
            report["stale_project_save_preserved_metadata"]=read(manifest)["physics_source"]==external["physics_source"]
            if not baseline:
                assert added==["scripts/新增A.py","scripts/新增B.py"]
                assert report["registration_kept_external_metadata"] and report["stale_project_save_preserved_metadata"]
                assert "physics_source" in refused["host_status"]
                external=read(manifest)
                external["physics_source"]=original_physics
                put(manifest,external)
                do("A","save_project")
                do("B","save_project")
                assert sorted(set(read(project.root/"project.json")["scripts"])-set(refs))==added
                report["subsequent_project_saves_kept_both"]=True
            assert all(sha256(p.read_bytes()).hexdigest()==v for p,v in protected.items())
            report["protected_files"]={p.name:v for p,v in protected.items()}
            for name in counts:
                path=send(name,"exit")
                until=monotonic()+6
                while not path.exists() and monotonic()<until:
                    sleep(.02)
                assert path.exists()
            assert all(desk.kernel.WaitForSingleObject(h,7000)==0 for h in processes)
            return report
        finally:
            for h in processes:
                if desk.kernel.WaitForSingleObject(h,0)!=0:
                    desk.kernel.TerminateProcess(h,2)
                    desk.kernel.WaitForSingleObject(h,3000)
                desk.kernel.CloseHandle(h)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--worker",choices=["A","B"])
    p.add_argument("--root",type=Path)
    p.add_argument("--baseline",action="store_true")
    p.add_argument("--report",type=Path)
    args=p.parse_args()
    if args.worker:
        try:
            worker(args.root,args.worker)
        except BaseException:
            (args.root/args.worker/"error.log").write_text(traceback.format_exc(),encoding="utf8")
            raise
    else:
        with TemporaryDirectory(prefix="双窗口 源码验收 ") as tmp:
            result=scenario(Path(tmp),args.baseline)
        if args.report:
            args.report.write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n",encoding="utf8")
        print(json.dumps(result,ensure_ascii=True))
