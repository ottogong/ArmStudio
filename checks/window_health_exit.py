"""Terminate only a dedicated disposable ArmStudio process and verify its observer can finalize."""
import argparse
import ctypes as ct
from ctypes import wintypes as wt
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic,sleep

HERE=Path(__file__).resolve()
ROOT=HERE.parents[1]
sys.path.insert(0,str(ROOT))
sys.path.insert(0,str(HERE.parent))


def worker(root,channel):
    sys.path.insert(0,str(root))
    from PySide6 import QtCore as C,QtWidgets as W
    from studio.ui import MainWindow
    from studio.project import Project
    app=W.QApplication([])
    project=Project.open(root/"examples/V2_J1_J2").save_as(channel/"一次性工程")
    host=MainWindow(project)
    host.show()
    host.show_tool("gamepad")
    m=host.window_health
    m.start(25)
    def announce():
        if m.process is not None and m.path.is_file():
            data=dict(pid=os.getpid(),handle=int(host.winId()),observer=int(m.process.processId()),path=str(m.path))
            stamp=channel/"ready.tmp"
            stamp.write_text(json.dumps(data),"utf8")
            stamp.replace(channel/"ready.json")
        else:
            C.QTimer.singleShot(40,announce)
    C.QTimer.singleShot(50,announce)
    return app.exec()


def records(path):
    if path is None or not path.exists():
        return []
    return [json.loads(line) for line in path.read_bytes().splitlines() if line.endswith(b"}")]


def run(root,channel):
    from portable_gui_launcher import PrivateDesktop
    with PrivateDesktop() as desk:
        env=dict(os.environ,QT_QPA_PLATFORM="windows",ARMSTUDIO_SETTINGS_DIR=str(channel/"设置"),
                 PYTHONUTF8="1")
        exe=root/"runtime/pythonw.exe" if (root/"runtime/pythonw.exe").exists() else Path(sys.executable).with_name("pythonw.exe")
        desk.start(exe,["-B","-X","utf8",HERE,"--app-root",root,"--worker",channel],channel,env)
        ready=channel/"ready.json"
        t=monotonic()+22
        data=None
        path=None
        while monotonic()<t:
            if ready.exists() and not data:
                data=json.loads(ready.read_bytes())
                path=Path(data["path"]).resolve()
                assert path.is_relative_to(channel)
            if len(records(path))>=5:
                break
            sleep(.05)
        assert path and len(records(path))>=5,desk.windows()
        # Only terminate the exact PID and HWND that we launched on the private
        # desktop. The observer PID is joined, never terminated.
        hwnd,pid=data["handle"],data["pid"]
        assert any(w[0]==hwnd and w[3]==pid and "V2" in w[1] for w in desk.windows())
        desk.kernel.OpenProcess.argtypes=[wt.DWORD,wt.BOOL,wt.DWORD]
        desk.kernel.OpenProcess.restype=wt.HANDLE
        proc=desk.kernel.OpenProcess(0x100001,False,pid)
        observer=desk.kernel.OpenProcess(0x100000,False,data["observer"])
        assert proc and observer
        try:
            before=records(path)
            assert desk.kernel.TerminateProcess(proc,77)
            assert desk.kernel.WaitForSingleObject(proc,8000)==0
            assert desk.kernel.WaitForSingleObject(observer,6000)==0
        finally:
            desk.kernel.CloseHandle(proc)
            desk.kernel.CloseHandle(observer)
        after=records(path)
        assert after[-1]["event"]=="end" and after[-1]["reason"] in ("parent_exited","input_closed"),after[-1]
        samples=[r for r in after if r["event"]=="sample"]
        assert len(samples)>=4 and all(r["windows"] for r in before if r["event"]=="sample")
        return dict(private_desktop=True,test_app_terminated=True,report_was_already_readable=True,
                    samples=len(samples),last_reason=after[-1]["reason"],separate_observer_exited=True)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--app-root",type=Path,default=ROOT)
    parser.add_argument("--worker",type=Path)
    parser.add_argument("--report",type=Path)
    args=parser.parse_args()
    if args.worker:
        raise SystemExit(worker(args.app_root.resolve(),args.worker.resolve()))
    with TemporaryDirectory(prefix="ArmStudio 窗口退出 ") as td:
        out=json.dumps(run(args.app_root.resolve(),Path(td)),indent=2)
        if args.report:
            args.report.write_text(out+"\n","utf8")
        print(out)
