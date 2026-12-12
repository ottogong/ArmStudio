"""Verify an actual portable ZIP after relocation on Windows. No physical input devices are opened."""
import argparse
import ctypes as ct
from ctypes import wintypes as wt
import hashlib
from importlib import metadata
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import mkdtemp
from time import monotonic, sleep
from unittest.mock import patch
from zipfile import ZipFile


def exe_of(pid):
    k=ct.WinDLL("kernel32",use_last_error=True)
    k.OpenProcess.argtypes=[wt.DWORD,wt.BOOL,wt.DWORD]
    k.OpenProcess.restype=wt.HANDLE
    k.QueryFullProcessImageNameW.argtypes=[wt.HANDLE,wt.DWORD,wt.LPWSTR,ct.POINTER(wt.DWORD)]
    k.CloseHandle.argtypes=[wt.HANDLE]
    h=k.OpenProcess(0x1000,False,pid)
    if not h:
        return None
    try:
        buf=ct.create_unicode_buffer(32768)
        length=wt.DWORD(len(buf))
        return Path(buf.value).resolve() if k.QueryFullProcessImageNameW(h,0,buf,ct.byref(length)) else None
    finally:
        k.CloseHandle(h)


def launcher_window(root):
    user=ct.WinDLL("user32",use_last_error=True)
    callback_type=ct.WINFUNCTYPE(wt.BOOL,wt.HWND,wt.LPARAM)
    user.EnumWindows.argtypes=[callback_type,wt.LPARAM]
    user.GetWindowTextW.argtypes=[wt.HWND,wt.LPWSTR,ct.c_int]
    user.GetWindowThreadProcessId.argtypes=[wt.HWND,ct.POINTER(wt.DWORD)]
    matches=[]
    expected=(root/"runtime/python.exe").resolve()
    @callback_type
    def check(hwnd,_):
        title=ct.create_unicode_buffer(1024)
        user.GetWindowTextW(hwnd,title,1024)
        if "ArmStudio" in title.value and user.IsWindowVisible(hwnd):
            pid=wt.DWORD()
            user.GetWindowThreadProcessId(hwnd,ct.byref(pid))
            if exe_of(pid.value)==expected:
                matches.append((hwnd,pid.value,title.value))
        return True
    user.EnumWindows(check,0)
    return matches


def until(fn, pump=lambda:None,seconds=25):
    end=monotonic()+seconds
    while monotonic()<end:
        pump()
        if result:=fn():
            return result
        sleep(.025)
    raise AssertionError("timeout: "+repr(fn))


def isolated_gui(root,work):
    from PySide6 import QtCore as C,QtGui as G,QtTest as T,QtWidgets as W
    import cv2,glfw,mujoco,numpy as np,serial
    from studio.project import Project
    from studio.ui import MainWindow
    exe=(root/"runtime/python.exe").resolve()
    assert Path(sys.executable).resolve()==exe
    assert all(Path(p).resolve().is_relative_to(root) for p in sys.path),sys.path
    assert sys.flags.isolated and (sys.flags.no_site or sys.flags.no_user_site)
    manifest=json.loads((root/"portable-manifest.json").read_bytes())
    for row in manifest["downloads"]:
        if "version" in row:
            assert metadata.version(row["name"])==row["version"]
    licenses={}
    for name,files in manifest["third_party_license_paths"].items():
        base=root/"THIRD-PARTY"/name
        assert files and all((base/f).is_file() for f in files)
        licenses[name]=len(files)
    cad_volume=None
    if "cadquery-ocp-novtk" in licenses:
        from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
        from OCP.BRepGProp import BRepGProp
        from OCP.GProp import GProp_GProps
        props=GProp_GProps()
        BRepGProp.VolumeProperties_s(BRepPrimAPI_MakeBox(1.,2.,3.).Shape(),props)
        cad_volume=props.Mass()
        assert abs(cad_volume-6.)<1e-10
    assert (root/"THIRD-PARTY/CPython/licenses/LICENSE.openssl-3.txt").is_file()
    for name in ("PySide6_Essentials","shiboken6"):
        for filename in ("LGPL-3.0-only.txt","GPL-2.0-only.txt","GPL-3.0-only.txt"):
            assert (root/"THIRD-PARTY"/name/"upstream-LICENSES"/filename).stat().st_size>5000
    project=Project.open(root/"examples/bench").save_as(work/"实验 工程")
    app=W.QApplication([])
    host=MainWindow(project)
    host.show()
    until(lambda:not host.viewport.image.isNull(),app.processEvents)
    assert not host._render_failed
    libs=[str(Path(v).resolve().relative_to(root)) for v in C.QCoreApplication.libraryPaths()]
    script=project.root/"scripts/移动 相机.py"
    script.write_text("""import json, os, sys
from pathlib import Path
import cv2
arm.set_target("shoulder", .12)
arm.wait(.25)
frame = arm.capture("overhead", depth=True)
record = {"pid": os.getpid(), "python": sys.executable, "image": list(frame["bgr"].shape),
          "depth": list(frame["depth"].shape), "time": frame["time"], "angle": arm.joints()["shoulder"]["value"]}
(Path(arm.project_dir()) / "capture-check.json").write_text(json.dumps(record), encoding="utf8")
print("portable-F5-complete")
""",encoding="utf8")
    host.findChild(G.QAction,"action_editor").trigger()
    editor=host.workbenches["editor"]
    editor.open_path(script)
    editor.raise_()
    editor.activateWindow()
    editor.code.setFocus()
    app.processEvents()
    assert editor.actions["run"].shortcut().toString()=="F5"
    T.QTest.keyClick(editor.code,C.Qt.Key_F5)
    until(lambda:host.runner.active,app.processEvents)
    until(lambda:not host.runner.active,app.processEvents)
    f5=json.loads((project.root/"capture-check.json").read_bytes())
    assert f5["pid"]!=os.getpid() and Path(f5["python"]).resolve()==exe
    assert f5["image"][:2]==f5["depth"] and f5["image"][2]==3 and f5["angle"]>.05
    assert "portable-F5-complete" in Path(host.runner.last_record).read_text(encoding="utf8")
    editor.close()
    host.findChild(G.QAction,"action_vision").trigger()
    lab=host.workbenches["vision"]
    lab.sample()
    until(lambda:lab.index==0 and not lab.pending,app.processEvents)
    assert exe_of(lab.proc.pid)==exe
    camera_src_pid=lab.proc.pid
    assert lab.canvas.original is not None and lab.result
    lab.close()
    host.findChild(G.QAction,"action_gamepad").trigger()
    pad=host.workbenches["gamepad"]
    pad.open_usb_assistant()
    assistant=pad.usb_assistant
    until(lambda:assistant.devices.count()>0,app.processEvents)
    joy_pid=assistant.process.processId()
    assert joy_pid and exe_of(joy_pid)==exe
    slots=len(assistant.slots)
    assistant.close()
    pad.close()
    mounted_step=None
    if cad_volume is not None:
        host.session.pause()
        host.findChild(G.QAction,"action_step_parts").trigger()
        parts=host.workbenches["step_parts"]
        parts.findChild(W.QPushButton,"stepExample").click()
        until(lambda:parts.proc and parts.proc.processId(),app.processEvents)
        assert exe_of(parts.proc.processId())==exe
        until(lambda:parts.proc is None,app.processEvents)
        assert parts.nodes and sum(parts.leaf(n) for n in parts.nodes.values())==4,parts.status.text()
        parts.filter.setText("Gauge")
        parts.tree.setCurrentItem(parts.items["1"])
        parts.map_button.click()
        assert len(parts.mapping)==2,parts.status.text()
        parts.build.click()
        until(lambda:parts.mode=="ready" or parts.proc is None,app.processEvents)
        assert parts.mode=="ready" and exe_of(parts.proc.processId())==exe,parts.status.text()
        until(lambda:not parts.view.image.isNull(),app.processEvents)
        proposal=parts.proposal
        old_robot=host.project.data["robot"]
        parts.apply.click()
        assert "已保存 2 个" in parts.status.text(),parts.status.text()
        reopened=Project.open(project.root)
        meshes=[name for name in proposal["files"] if name.endswith(".stl")]
        assert reopened.data["robot"]!=old_robot and len(meshes)==2
        assert all((reopened.root/rel).is_file() for rel in meshes)
        mounted_step=dict(scanned_leaf_parts=4,saved_occurrences=2,meshes=meshes,
                          scan_and_preview_from_bundled_exe=True)
        parts.close()
    rendered=[host.viewport.image.width(),host.viewport.image.height()]
    host.close()
    from studio.gamepad_exchange import SnapshotReader
    take=root/"examples/bench/input/recordings/keyboard-demo.pad.json"
    dest=work/"模拟手柄 快照.json"
    cmd=[str(exe),"-I","-S",str(root/"studio/gamepad_tape.py"),str(take),str(dest),"--lead",".15"]
    with subprocess.Popen(cmd,stdout=subprocess.PIPE,stderr=subprocess.PIPE) as proc:
        first=json.loads(proc.stdout.readline())
        assert first["event"]=="started" and exe_of(proc.pid)==exe
        reader=SnapshotReader(dest)
        active=False
        while proc.poll() is None:
            s=reader.read()
            active|=s.enable and any(s.axes.values())
            sleep(.01)
        assert proc.returncode==0 and active and not reader.read().enable
    report=dict(python_version=sys.version.split()[0],architecture=ct.sizeof(ct.c_void_p)*8,isolated=sys.flags.isolated,
                module_paths=["." if Path(p)==root else str(Path(p).relative_to(root)) for p in sys.path],qt_library_paths=libs,
                distributions=len(licenses),licenses=licenses,cad_box_volume_mm3=cad_volume,step_ui=mounted_step,
                viewport=rendered,gui_pid=os.getpid(),f5=f5,
                vision_worker_pid=camera_src_pid,glfw_collector_pid=joy_pid,physical_slots_readonly=slots,
                replay_published_active_then_neutral=bool(active),versions=dict(cv=cv2.__version__,mujoco=mujoco.__version__,
                numpy=np.__version__,glfw=glfw.__version__,serial=serial.__version__))
    (work/"gui.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf8")


def outer(archive,dest,evidence):
    dest.mkdir(parents=True,exist_ok=True)
    work=Path(mkdtemp(prefix="离线 中文路径 ",dir=dest)).resolve()
    with ZipFile(archive) as z:
        z.extractall(work)
    root=work/"ArmStudio"
    hostile=work/"假 Python"
    hostile.mkdir()
    (hostile/"sitecustomize.py").write_text("raise RuntimeError('outside import path')\n",encoding="utf8")
    win=Path(os.environ["SYSTEMROOT"])
    env=dict(os.environ,PATH=str(hostile),PYTHONPATH=str(hostile),PYTHONHOME=str(hostile),PYTHONUSERBASE=str(hostile),
             HTTP_PROXY="http://127.0.0.1:1",HTTPS_PROXY="http://127.0.0.1:1",NO_PROXY="",
             APPDATA=str(work/"测试 profile/Roaming"),LOCALAPPDATA=str(work/"测试 profile/Local"))
    cmd=win/"System32/cmd.exe"
    smoke=work/"验收.py"
    smoke.write_bytes(Path(__file__).read_bytes())
    shortcut_titles=[]
    with patch.dict(os.environ,env,clear=True):
        os.startfile(str(root/"start.cmd"),"open",cwd=str(work),show_cmd=0)
        hw,pid,title=until(lambda:next(iter(launcher_window(root)),None))
        user=ct.WinDLL("user32",use_last_error=True)
        user.PostMessageW.argtypes=[wt.HWND,wt.UINT,wt.WPARAM,wt.LPARAM]
        user.PostMessageW(hw,0x0010,0,0)
        until(lambda:not launcher_window(root))
        if (root/"V1-gamepad.cmd").is_file():
            os.startfile(str(root/"V1-gamepad.cmd"),"open",cwd=str(hostile),show_cmd=0)
            def opened_handpad():
                windows=launcher_window(root)
                host=next((win for win in windows if "B125" in win[2]),None)
                pad=next((win for win in windows if win[2]=="手柄控制 · ArmStudio"),None)
                return (host,pad) if host and pad and host[1]==pad[1] else None
            main,handpad=until(opened_handpad)
            shortcut_titles=[main[2],handpad[2]]
            user.PostMessageW(handpad[0],0x0010,0,0)
            user.PostMessageW(main[0],0x0010,0,0)
            until(lambda:not launcher_window(root))
        for args in (["tools/check_runtime.py"],["-m","pip","check"],
                     [str(smoke),"--inside",str(root),str(work)]):
            result=subprocess.run([str(cmd),"/d","/c","python.cmd",*args],cwd=root,env=env,timeout=150,
                                  capture_output=True,creationflags=subprocess.CREATE_NO_WINDOW)
            if result.returncode:
                enc="utf8" if result.stderr.isascii() else "mbcs"
                raise RuntimeError((result.stdout+result.stderr).decode(enc,errors="replace"))
    report=json.loads((work/"gui.json").read_bytes())
    # Store paths as portable references; the local extraction is reported separately.
    report["f5"]["python_relative"]=str(Path(report["f5"].pop("python")).relative_to(root))
    manifest=json.loads((root/"portable-manifest.json").read_bytes())
    with archive.open("rb") as f:
        archive_hash=hashlib.file_digest(f,"sha256").hexdigest()
    report.update(archive=archive.name,sha256=archive_hash,bytes=archive.stat().st_size,
                  git_commit=manifest["application_git_commit"],shell_open_title=title,shell_open_pid=pid,
                  hostile_PATH_PYTHONPATH_PYTHONHOME=True,public_http_proxy_unreachable=True,
                  package_check="No broken requirements found",extracted_unicode_and_spaces=True,
                  v1_shortcut_windows=shortcut_titles)
    evidence.write_text(json.dumps(report,indent=2,ensure_ascii=False)+"\n",encoding="utf8")
    print("unzipped",root)
    print(json.dumps(report,ensure_ascii=True))


if __name__=="__main__":
    if sys.argv[1:2]==["--inside"]:
        isolated_gui(Path(sys.argv[2]).resolve(),Path(sys.argv[3]).resolve())
    else:
        parser=argparse.ArgumentParser()
        parser.add_argument("archive",type=Path)
        parser.add_argument("--dest",type=Path,required=True)
        parser.add_argument("--evidence",type=Path,default=Path(__file__).resolve().parents[1]/"evidence/portable-windows.json")
        args=parser.parse_args()
        outer(args.archive.resolve(),args.dest.resolve(),args.evidence.resolve())
