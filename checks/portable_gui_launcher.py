"""Windows 私有桌面验收便携 EXE、相对项目路径、F5 输出与异常。"""
import argparse
import ctypes as ct
from ctypes import wintypes as wt
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from uuid import uuid4
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools.portable_gui_launcher import MEMBER, build_gui_launcher
from portable_cad import readonly_install
from portable_runtime import exe_of


class StartupInfo(ct.Structure):
    _fields_ = [("cb", wt.DWORD), ("reserved", wt.LPWSTR), ("desktop", wt.LPWSTR), ("title", wt.LPWSTR),
                *((n, wt.DWORD) for n in ("x","y","width","height","charsX","charsY","fill","flags")),
                ("show", wt.WORD), ("reserved2", wt.WORD), ("bytes", ct.c_void_p),
                ("stdin", wt.HANDLE), ("stdout", wt.HANDLE), ("stderr", wt.HANDLE)]


class ProcessInfo(ct.Structure):
    _fields_ = [("process", wt.HANDLE), ("thread", wt.HANDLE), ("pid", wt.DWORD), ("tid", wt.DWORD)]


class PrivateDesktop:
    def __enter__(self):
        self.name = "ArmStudio-check-"+uuid4().hex
        self.user = ct.WinDLL("user32", use_last_error=True)
        self.kernel = ct.WinDLL("kernel32", use_last_error=True)
        self.user.CreateDesktopW.argtypes = [wt.LPCWSTR, wt.LPCWSTR, ct.c_void_p, wt.DWORD, wt.DWORD, ct.c_void_p]
        self.user.CreateDesktopW.restype = wt.HANDLE
        self.user.CloseDesktop.argtypes = [wt.HANDLE]
        self.kernel.CreateProcessW.argtypes = [wt.LPCWSTR,wt.LPWSTR,ct.c_void_p,ct.c_void_p,wt.BOOL,wt.DWORD,
            ct.c_void_p,wt.LPCWSTR,ct.POINTER(StartupInfo),ct.POINTER(ProcessInfo)]
        self.kernel.CloseHandle.argtypes = [wt.HANDLE]
        self.kernel.WaitForSingleObject.argtypes = [wt.HANDLE,wt.DWORD]
        self.kernel.TerminateProcess.argtypes = [wt.HANDLE,wt.UINT]
        self.kernel.GetExitCodeProcess.argtypes = [wt.HANDLE,ct.POINTER(wt.DWORD)]
        self.user.PostMessageW.argtypes = [wt.HWND,wt.UINT,wt.WPARAM,wt.LPARAM]
        self.callback = ct.WINFUNCTYPE(wt.BOOL,wt.HWND,wt.LPARAM)
        self.user.EnumDesktopWindows.argtypes = [wt.HANDLE,self.callback,wt.LPARAM]
        self.user.IsWindowVisible.argtypes = [wt.HWND]
        self.user.GetWindowTextW.argtypes = [wt.HWND,wt.LPWSTR,ct.c_int]
        self.user.GetClassNameW.argtypes = [wt.HWND,wt.LPWSTR,ct.c_int]
        self.user.GetWindowThreadProcessId.argtypes = [wt.HWND,ct.POINTER(wt.DWORD)]
        self.handle = self.user.CreateDesktopW(self.name,None,None,0,0x1ff,None)
        if not self.handle:
            raise ct.WinError(ct.get_last_error())
        self.proc = None
        return self

    def start(self, exe, args, cwd, env):
        startup = StartupInfo(cb=ct.sizeof(StartupInfo), desktop=self.name)
        info = ProcessInfo()
        block = ct.create_unicode_buffer("\0".join(f"{k}={v}" for k,v in sorted(env.items(), key=lambda kv: kv[0].upper()))+"\0")
        cmd = ct.create_unicode_buffer(subprocess.list2cmdline([str(exe), *map(str,args)]))
        if not self.kernel.CreateProcessW(str(exe),cmd,None,None,False,0x400,block,str(cwd),ct.byref(startup),ct.byref(info)):
            raise ct.WinError(ct.get_last_error())
        self.kernel.CloseHandle(info.thread)
        self.proc = info.process

    def windows(self):
        seen = []
        @self.callback
        def record(hwnd, _):
            if self.user.IsWindowVisible(hwnd):
                title = ct.create_unicode_buffer(512)
                cls = ct.create_unicode_buffer(96)
                pid = wt.DWORD()
                self.user.GetWindowTextW(hwnd,title,512)
                self.user.GetClassNameW(hwnd,cls,96)
                self.user.GetWindowThreadProcessId(hwnd,ct.byref(pid))
                seen.append((hwnd,title.value,cls.value,pid.value))
            return True
        self.user.EnumDesktopWindows(self.handle,record,0)
        assert not any(w[2]=="ConsoleWindowClass" for w in seen), seen
        return seen

    def wait(self, predicate, seconds=30):
        end = monotonic()+seconds
        while monotonic()<end:
            seen = self.windows()
            if value:=predicate(seen):
                return value
            if self.kernel.WaitForSingleObject(self.proc,0)==0:
                code=wt.DWORD()
                self.kernel.GetExitCodeProcess(self.proc,ct.byref(code))
                raise RuntimeError(f"窗口进程提前结束，退出码 {code.value}，可见窗口 {seen}")
            sleep(.035)
        raise AssertionError(f"等待 GUI 超时，私有桌面的可见窗口为 {seen}")

    def finish(self, hwnd):
        self.user.PostMessageW(hwnd,0x10,0,0)
        assert self.kernel.WaitForSingleObject(self.proc,12000)==0, self.windows()
        code = wt.DWORD()
        self.kernel.GetExitCodeProcess(self.proc,ct.byref(code))
        assert code.value==0, code.value
        self.kernel.CloseHandle(self.proc)
        self.proc=None

    def __exit__(self,*_):
        if self.proc:
            self.kernel.TerminateProcess(self.proc,1)
            self.kernel.WaitForSingleObject(self.proc,3000)
            self.kernel.CloseHandle(self.proc)
        self.user.CloseDesktop(self.handle)


def icon_matches(exe, icon):
    k = ct.WinDLL("kernel32",use_last_error=True)
    k.LoadLibraryExW.argtypes = [wt.LPCWSTR,wt.HANDLE,wt.DWORD]
    k.LoadLibraryExW.restype = wt.HMODULE
    k.FindResourceW.argtypes = [wt.HMODULE,ct.c_void_p,ct.c_void_p]
    k.FindResourceW.restype = wt.HANDLE
    k.LoadResource.argtypes = [wt.HMODULE,wt.HANDLE]
    k.LoadResource.restype = wt.HANDLE
    k.LockResource.argtypes = [wt.HANDLE]
    k.LockResource.restype = ct.c_void_p
    k.SizeofResource.argtypes = [wt.HMODULE,wt.HANDLE]
    k.FreeLibrary.argtypes = [wt.HMODULE]
    handle = k.LoadLibraryExW(str(exe),None,2)
    assert handle
    def resource(kind, n):
        ref = k.FindResourceW(handle,n,kind)
        assert ref
        return ct.string_at(k.LockResource(k.LoadResource(handle,ref)),k.SizeofResource(handle,ref))
    try:
        group=resource(14,101)
        assert group[:6]==icon[:6]
        count=struct.unpack_from("<H",icon,4)[0]
        for i in range(count):
            row=icon[6+i*16:22+i*16]
            entry=group[6+i*14:20+i*14]
            size,offset=struct.unpack_from("<II",row,8)
            assert entry[:12]==row[:12] and resource(3,int.from_bytes(entry[12:],"little"))==icon[offset:offset+size]
        return count
    finally:
        k.FreeLibrary(handle)


def rebuild(root, workspace, expected):
    """重建双方来源路径，检查可重复字节和首次运行时的备用可执行文件。"""
    scratch=workspace/"重建 输入"
    runtime=scratch/"runtime"
    (scratch/"assets").mkdir(parents=True)
    shutil.copyfile(root/"assets/armstudio.ico",scratch/"assets/armstudio.ico")
    runtime.mkdir()
    shutil.copyfile(root/"runtime/pythonw.exe",runtime/"pythonw.exe")
    direct=Path("runtime/Lib/site-packages")/MEMBER
    if (root/direct).exists():
        (scratch/direct).parent.mkdir(parents=True)
        shutil.copyfile(root/direct,scratch/direct)
    wheel_rel=Path("runtime/Lib/ensurepip/_bundled")
    shutil.copytree(root/wheel_rel,scratch/wheel_rel)
    assert build_gui_launcher(scratch)==expected
    if (scratch/direct).is_file():
        (scratch/direct).unlink()
    fallback=build_gui_launcher(scratch)
    assert ".whl!/" in fallback["stub"]
    alt=root/"备用来源验收.exe"
    shutil.copyfile(scratch/"ArmStudio.exe",alt)
    return alt,fallback


SCRIPT = '''import ctypes, json, os, sys
from pathlib import Path
from PySide6.QtCore import QLibraryInfo
root = Path(arm.project_dir())
arm.set_target("shoulder", .18)
arm.wait(.20)
data = dict(executable=sys.executable, child_pid=os.getpid(), console=ctypes.windll.kernel32.GetConsoleWindow(),
            q=arm.joints()["shoulder"]["value"], path=os.environ["PATH"], pythonpath=os.getenv("PYTHONPATH"),
            plugin_override=os.getenv("QT_PLUGIN_PATH"), qt=QLibraryInfo.path(QLibraryInfo.PluginsPath))
(root/"F5反馈.json").write_text(json.dumps(data),encoding="utf8")
print("中文标准输出 · 已移动")
print("中文诊断输出",file=sys.stderr)
raise ValueError("可定位的中文异常")
'''


def run(root, work):
    manifest=json.loads((root/"portable-manifest.json").read_bytes())
    info=manifest["gui_launcher"]
    exe=root/info["file"]
    assert sha256(exe.read_bytes()).hexdigest()==info["sha256"]
    assert sha256((root/info["license"]).read_bytes()).hexdigest()==info["license_sha256"]
    ico=(root/info["icon"]).read_bytes()
    assert sha256(ico).hexdigest()==info["icon_sha256"]
    count=icon_matches(exe,ico)
    alt, fallback=rebuild(root,work,info)
    project=work/"外部目录"/"中文 工程"
    shutil.copytree(root/"examples/bench",project,ignore=shutil.ignore_patterns("runs","__pycache__"))
    config=json.loads((project/"project.json").read_bytes())
    config.update(name="显式工程 · GUI",scripts=["scripts/入口.py"])
    (project/"project.json").write_text(json.dumps(config,ensure_ascii=False),encoding="utf8")
    (project/"scripts/入口.py").write_text(SCRIPT,encoding="utf8")
    cwd=project.parent
    hostile=cwd/"外部 Python 和 Qt"
    hostile.mkdir()
    (hostile/"sitecustomize.py").write_text("raise RuntimeError('unexpected path')\n",encoding="utf8")
    (cwd/"main.py").write_text("raise RuntimeError('unexpected working directory module')\n",encoding="utf8")
    env=dict(os.environ,PATH=str(hostile),PYTHONPATH=str(hostile),PYTHONHOME=str(hostile),PYTHONUSERBASE=str(hostile),
             QT_PLUGIN_PATH=str(hostile),QT_QPA_PLATFORM_PLUGIN_PATH=str(hostile),QML_IMPORT_PATH=str(hostile),
             APPDATA=str(work/"漫游"),LOCALAPPDATA=str(work/"本地"),ARMSTUDIO_SETTINGS_DIR=str(work/"设置"))
    expected=(root/"runtime/pythonw.exe").resolve()
    with readonly_install(root,template=root/"examples/bench/project.json"), PrivateDesktop() as desktop:
        desktop.start(exe,[],cwd,env)
        # 兼容用同一验收工具复验存档的旧版便携包。
        start_plane = (root/"studio/start_plane.py").is_file()
        title = "工作平面" if start_plane else "台架"
        default=desktop.wait(lambda ws:next((w for w in ws if title in w[1] and "ArmStudio" in w[1]),None))
        assert exe_of(default[3])==expected
        if start_plane:
            doc = json.loads((work/"设置/workplanes/工作平面/project.json").read_bytes())
            assert [obj["kind"] for obj in doc["scene"]] == ["table"]
        desktop.finish(default[0])
        desktop.start(exe,["中文 工程/project.json","--tool","editor"],cwd,env)
        main=desktop.wait(lambda ws:next((w for w in ws if "显式工程" in w[1] and "ArmStudio" in w[1]),None))
        editor=desktop.wait(lambda ws:next((w for w in ws if "入口.py" in w[1]),None))
        assert exe_of(main[3])==expected and main[3]==editor[3]
        desktop.user.PostMessageW(editor[0],6,1,0)  # WM_ACTIVATE, WA_ACTIVE
        desktop.user.PostMessageW(editor[0],7,0,0)  # WM_SETFOCUS
        desktop.user.PostMessageW(editor[0],0x100,0x74,0x003f0001)  # WM_KEYDOWN F5
        desktop.user.PostMessageW(editor[0],0x101,0x74,0xc03f0001)
        desktop.wait(lambda _: (project/"F5反馈.json").is_file())
        def finished_log(_):
            for path in (project/"runs").glob("*.jsonl"):
                lines=path.read_bytes().split(b"\n")[:-1]
                if lines and json.loads(lines[-1]).get("event")=="end":
                    return [json.loads(line) for line in lines]
        events=desktop.wait(finished_log)
        for stream, message in (("stdout","中文标准输出 · 已移动"),("stderr","中文诊断输出")):
            assert any(r["event"]=="output" and r.get("stream")==stream and message in r.get("text","") for r in events)
        tb=next(r["traceback"] for r in events if r["event"]=="exception")
        assert "ValueError: 可定位的中文异常" in tb and "入口.py" in tb
        child=json.loads((project/"F5反馈.json").read_bytes())
        assert Path(child["executable"]).resolve()==expected and child["child_pid"]!=main[3]
        assert child["console"]==0 and child["q"]>.10 and Path(child["qt"]).resolve().is_relative_to(root)
        assert child["pythonpath"] is None and child["plugin_override"] is None and str(hostile) not in child["path"]
        desktop.user.PostMessageW(editor[0],0x10,0,0)
        desktop.finish(main[0])
        desktop.start(alt,["中文 工程/project.json"],cwd,env)
        reopened=desktop.wait(lambda ws:next((w for w in ws if "显式工程" in w[1] and "ArmStudio" in w[1]),None))
        assert exe_of(reopened[3])==expected
        desktop.finish(reopened[0])
    return dict(exe_sha256=info["sha256"],icon_images=count,license=info["license"],private_desktop=True,
                default_title=default[1],explicit_relative_project=main[1],gui_interpreter="runtime/pythonw.exe",
                f5_worker_pid=child["child_pid"],f5_shoulder_rad=child["q"],stdout=True,stderr=True,exception=True,
                console_window_observed=False,relative_path_with_spaces=True,readonly_install=True,
                deterministic_rebuild=True,ensurepip_exe_sha256=fallback["sha256"],ensurepip_gui_started=True)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive",type=Path)
    parser.add_argument("--prepare-preview",metavar="GIT_REF",help="仅验收旧包加新启动器时，用固定提交的 GUI 源码搭建临时测试版")
    parser.add_argument("--report",type=Path)
    args=parser.parse_args()
    with TemporaryDirectory(prefix="启动器迁移 中文 ") as folder:
        work=Path(folder)
        with ZipFile(args.archive) as z:
            z.extractall(work)
        root=work/"ArmStudio"
        if args.prepare_preview:
            commit=subprocess.check_output(["git","rev-parse","--verify","--end-of-options",args.prepare_preview+"^{commit}"],
                                           cwd=ROOT,text=True).strip()
            data=subprocess.check_output(["git","archive","--format=zip",commit,"main.py","studio","assets","examples"],cwd=ROOT)
            with ZipFile(BytesIO(data)) as z:
                z.extractall(root)
            shutil.copyfile(ROOT/"assets/armstudio.ico",root/"assets/armstudio.ico")
            (root/"runtime/python312._pth").write_text(".\nDLLs\nLib\nLib/site-packages\n..\n",encoding="ascii")
            path=root/"portable-manifest.json"
            manifest=json.loads(path.read_bytes())
            manifest["gui_launcher"]=build_gui_launcher(root)
            path.write_text(json.dumps(manifest),encoding="utf8")
        relocated=work/"新位置 空格"
        root.rename(relocated)
        report=run(relocated,work)
        report["archive"]=args.archive.name
        report["preview_source"]=args.prepare_preview
    if args.report:
        args.report.parent.mkdir(parents=True,exist_ok=True)
        args.report.write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf8")
    print(json.dumps(report,ensure_ascii=False,indent=2))
