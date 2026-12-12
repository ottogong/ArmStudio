"""在独立 Windows 桌面用系统菜单最小化窗口，从外部进程探测 Qt 消息泵。"""
import argparse
import ctypes as ct
from ctypes import wintypes as wt
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import traceback

HERE = Path(__file__).resolve()
sys.path.insert(0,str(HERE.parent))


def put(path, data):
    tmp=path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data,ensure_ascii=False),encoding="utf8")
    os.replace(tmp,path)


def packet(path,busy=None):
    """测试请求与响应各自独立发布。短暂的 Windows 共享冲突在下一拍再读。"""
    try:
        raw=path.read_bytes()
    except FileNotFoundError:
        return None
    except PermissionError:
        if os.name!="nt":
            raise
        if busy is not None:
            busy.append(path.name)
        return None
    return json.loads(raw)


def verify_shared_read(channel):
    probe=channel/"已发布的响应.json"
    put(probe,{"seq":4})
    kernel=ct.WinDLL("kernel32",use_last_error=True)
    kernel.CreateFileW.argtypes=[wt.LPCWSTR,wt.DWORD,wt.DWORD,ct.c_void_p,wt.DWORD,wt.DWORD,wt.HANDLE]
    kernel.CreateFileW.restype=wt.HANDLE
    kernel.CloseHandle.argtypes=[wt.HANDLE]
    handle=kernel.CreateFileW(str(probe),0x80000000,0,None,3,0,None)
    if handle==ct.c_void_p(-1).value:
        raise ct.WinError(ct.get_last_error())
    try:
        locked=[]
        assert packet(probe,locked) is None and locked==[probe.name]
    finally:
        kernel.CloseHandle(handle)
    assert packet(probe)=={"seq":4}


@contextmanager
def observing_desktop(desk):
    # Win32 validates HWND in the calling thread's desktop. Its binding does not
    # change the interactive input desktop (no SwitchDesktop).
    u=desk.user
    u.GetThreadDesktop.argtypes=[wt.DWORD]
    u.GetThreadDesktop.restype=wt.HANDLE
    u.SetThreadDesktop.argtypes=[wt.HANDLE]
    original=u.GetThreadDesktop(desk.kernel.GetCurrentThreadId())
    if not u.SetThreadDesktop(desk.handle):
        raise ct.WinError(ct.get_last_error())
    try:
        yield
    finally:
        if not u.SetThreadDesktop(original):
            raise ct.WinError(ct.get_last_error())


def worker(root,source,channel):
    sys.path.insert(0,str(root))
    from PySide6 import QtCore as C, QtGui as G, QtTest as T, QtWidgets as W
    from studio.example_workspace import copy_template
    from studio.ui import MainWindow

    app=W.QApplication([])
    project=copy_template(source,channel/"个人工程")
    host=MainWindow(project)
    host.show()
    action=host.findChild(G.QAction,"action_gamepad")
    action.trigger()
    pad=host.workbenches["gamepad"]
    pad.view_button.setChecked(True)
    counts={"viewport":0,"pad_frames":0}
    def count_frames(obj,name,counter):
        original=getattr(obj,name)
        def counted(*args,**kwargs):
            counts[counter]+=1
            return original(*args,**kwargs)
        setattr(obj,name,counted)
    count_frames(host.viewport,"draw_scene","viewport")
    count_frames(pad.scene_view,"present","pad_frames")
    sequence=0

    def state():
        tool=host.workbenches["gamepad"]
        thumb=tool.keyboard.state()
        joint=host.session.joints()["J1"]
        return dict(pid=os.getpid(),host=int(host.winId()),pad=int(tool.winId()),qt=app.platformName(),
                    frame_counts=counts.copy(),project=project.data["name"],
                    minimized=tool.isMinimized(),maximized=tool.isMaximized(),host_min=host.isMinimized(),
                    preview=not tool.scene_view.frame.image.isNull(),image_key=tool.scene_view.frame.image.cacheKey(),
                    initial_instance=tool is pad,phase=tool.jog.phase,enabled=thumb.enable,lx=thumb.axes["LX"],
                    timer=tool.frequency.isActive(),target=joint["target"],feedback=joint["value"],
                    sim_s=host.session.clock)

    def read_request():
        nonlocal sequence
        if not (channel/"ready.json").exists() and not pad.scene_view.frame.image.isNull():
            import PySide6
            put(channel/"ready.json",dict(interpreter=sys.executable,qt_module=PySide6.__file__,**state()))
        path=channel/f"request-{sequence+1}.json"
        request=packet(path)
        if request is None:
            return
        sequence=request["seq"]
        try:
            op=request["op"]
            tool=host.workbenches["gamepad"]
            if op=="open":
                action.trigger()
            elif op=="enable":
                tool.start_button.click()
            elif op=="stick":
                T.QTest.keyPress(tool.keyboard,C.Qt.Key_Space)
                T.QTest.keyPress(tool.keyboard,C.Qt.Key_D)
            elif op=="release":
                T.QTest.keyRelease(tool.keyboard,C.Qt.Key_D)
                T.QTest.keyRelease(tool.keyboard,C.Qt.Key_Space)
            elif op!="state":
                raise ValueError(op)
            put(channel/f"reply-{sequence}.json",dict(seq=sequence,**state()))
        except Exception:
            put(channel/"error.json",traceback.format_exc())
            app.quit()

    timer=C.QTimer(interval=30)
    timer.timeout.connect(read_request)
    timer.start()
    return app.exec()


def process_sample(process):
    """Counters for this isolated child only; CPU seconds include simulation and the test observer."""
    kernel=ct.WinDLL("kernel32",use_last_error=True)
    class Memory(ct.Structure):
        _fields_=[("cb",wt.DWORD),("PageFaultCount",wt.DWORD)]+[(s,ct.c_size_t) for s in (
            "PeakWorkingSetSize","WorkingSetSize","QuotaPeakPagedPoolUsage","QuotaPagedPoolUsage",
            "QuotaPeakNonPagedPoolUsage","QuotaNonPagedPoolUsage","PagefileUsage","PeakPagefileUsage")]
    mem=Memory(cb=ct.sizeof(Memory));handles=wt.DWORD()
    kernel.K32GetProcessMemoryInfo.argtypes=[wt.HANDLE,ct.POINTER(Memory),wt.DWORD]
    kernel.GetProcessHandleCount.argtypes=[wt.HANDLE,ct.POINTER(wt.DWORD)]
    kernel.GetProcessTimes.argtypes=[wt.HANDLE]+[ct.POINTER(wt.FILETIME)]*4
    t=[wt.FILETIME() for _ in range(4)]
    if not (kernel.K32GetProcessMemoryInfo(process,ct.byref(mem),mem.cb) and
            kernel.GetProcessHandleCount(process,ct.byref(handles)) and
            kernel.GetProcessTimes(process,*map(ct.byref,t))):
        raise ct.WinError(ct.get_last_error())
    cpu=sum(((v.dwHighDateTime<<32)|v.dwLowDateTime) for v in t[2:])/1.e7
    return dict(cpu_s=round(cpu,4),working_set_mib=round(mem.WorkingSetSize/(1024**2),2),handles=handles.value)


def exercise(root,source,channel,cycles,results,dwell_seconds=0):
    sys.path.insert(0,str(HERE.parent))
    from portable_gui_launcher import PrivateDesktop

    failures=results["failures"]
    def check(name, passed):
        if not passed:
            failures.append(name)

    def until(test, label, seconds=8):
        deadline=monotonic()+seconds
        while monotonic()<deadline:
            error=packet(channel/"error.json")
            if error:
                raise RuntimeError(error)
            if val:=test():
                return val
            sleep(.025)
        raise TimeoutError(label)

    verify_shared_read(channel)
    results["delayed_reply_file_read_verified"]=True
    with PrivateDesktop() as desk, observing_desktop(desk):
        env=dict(os.environ,QT_QPA_PLATFORM="windows",ARMSTUDIO_SETTINGS_DIR=str(channel/"设置"))
        shipped=root/"runtime"/"pythonw.exe"
        runtime=shipped if shipped.is_file() else Path(sys.executable).with_name("pythonw.exe")
        desk.start(runtime,
                   ["-B","-X","utf8",HERE,"--app-root",root,"--project",source,"--worker",channel],channel,env)
        ready=channel/"ready.json"
        busy=[]
        initial=until(lambda:packet(ready,busy),"进程未能建立原生窗口",30)
        results.update(interpreter=initial["interpreter"],qt_module=initial["qt_module"],shipped_runtime=shipped.is_file())
        if shipped.is_file():
            assert Path(initial["interpreter"]).resolve()==shipped.resolve()
            assert Path(initial["qt_module"]).resolve().is_relative_to(shipped.parent)
        results.update(platform=initial["qt"],child_pid=initial["pid"],physical_gamepad=False,project=initial["project"])
        host,pad=initial["host"],initial["pad"]
        u=desk.user
        u.IsIconic.argtypes=[wt.HWND]
        u.IsZoomed.argtypes=[wt.HWND]
        u.SendMessageTimeoutW.argtypes=[wt.HWND,wt.UINT,wt.WPARAM,wt.LPARAM,wt.UINT,wt.UINT,
                                        ct.POINTER(ct.c_size_t)]
        u.SendMessageTimeoutW.restype=ct.c_ssize_t
        latencies=[]
        def responsive(handle):
            value=ct.c_size_t()
            t=monotonic()
            ok=u.SendMessageTimeoutW(handle,0,0,0,2,2000,ct.byref(value))  # WM_NULL, SMTO_ABORTIFHUNG
            latencies.append(round(1000*(monotonic()-t),1))
            if not ok:
                raise TimeoutError(f"Win32 窗口 {handle} 探测失败，耗时 {latencies[-1]}ms，错误码 {ct.get_last_error()}")
        seq=0
        def request(op="state"):
            nonlocal seq
            responsive(host)
            responsive(pad)
            seq+=1
            put(channel/f"request-{seq}.json",dict(seq=seq,op=op))
            reply=channel/f"reply-{seq}.json"
            def matched():
                answer=packet(reply,busy)
                if answer is not None and answer["seq"]==seq:
                    return answer
            return until(matched,f"Qt 定时器未响应控制请求 {seq}")
        def system(hwnd,command):
            if not u.PostMessageW(hwnd,0x112,command,0):
                raise ct.WinError(ct.get_last_error())
        def restore(hwnd):
            system(hwnd,0xf120)  # SC_RESTORE
            until(lambda:not u.IsIconic(hwnd),"系统还原窗口失败")
        def drive():
            state=request("enable")
            assert state["phase"]=="ready", state
            request("stick")
            until(lambda:request()["phase"]=="active","本地键盘未接管")
            def moved():
                current=request()
                return current if abs(current["feedback"]-state["feedback"])>.008 else None
            return until(moved,"J1 实际反馈未移动")
        def parked(kind,first):
            if not dwell_seconds:return
            start=monotonic()
            notes=results.setdefault("sustained_minimize",{})
            samples=[]
            memo=notes[kind]=dict(requested_wall_s=dwell_seconds,samples=samples)
            while True:
                now=monotonic()
                seqstart=len(latencies)
                reading=request()
                assert u.IsIconic(pad if kind=="floating_only" else host)
                row=dict(elapsed_s=round(now-start,3),phase=reading["phase"],
                         target=reading["target"],native_probe_ms=latencies[seqstart:],
                         pad_frames=reading["frame_counts"]["pad_frames"],viewport_frames=reading["frame_counts"]["viewport"],
                         **process_sample(desk.proc))
                samples.append(row)
                assert row["phase"]=="off" and not reading["timer"] and not reading["enabled"]
                assert abs(row["target"]-first["target"])<1e-8
                assert row["pad_frames"]==first["frame_counts"]["pad_frames"]
                if kind=="owner_and_tools":
                    assert row["viewport_frames"]==first["frame_counts"]["viewport"]
                remain=dwell_seconds-(monotonic()-start)
                if remain<=0:break
                sleep(min(15.,remain))
            memo.update(actual_wall_s=round(monotonic()-start,3),max_native_probe_ms=max(max(r["native_probe_ms"]) for r in samples),
                        working_set_mib=[min(r["working_set_mib"] for r in samples),max(r["working_set_mib"] for r in samples)],
                        cpu_seconds_used=round(samples[-1]["cpu_s"]-samples[0]["cpu_s"],3),
                        handle_range=[min(r["handles"] for r in samples),max(r["handles"] for r in samples)])
        until(lambda:request()["preview"],"没有三维预览")
        results["initial_preview"]=True
        results["cycles"]=[]
        for i in range(cycles):
            was_maximized=bool(i%2)
            if was_maximized:
                system(pad,0xf030)  # SC_MAXIMIZE
                until(lambda:u.IsZoomed(pad),"最大化操作失败")
            elif u.IsZoomed(pad):
                system(pad,0xf120)
                until(lambda:not u.IsZoomed(pad),"未从最大化返回普通窗口")
            before=drive()
            system(pad,0xf020)  # SC_MINIMIZE as issued by the native caption button
            until(lambda:u.IsIconic(pad),"未收到真实原生最小化状态")
            sleep(.2)
            small=request()
            neutral=not small["enabled"] and small["lx"]==0 and small["phase"]=="off" and not small["timer"]
            check(f"第 {i+1} 次最小化后仍控制关节",neutral)
            goal=small["target"]
            sleep(.18)
            after=request()
            check(f"第 {i+1} 次最小化后目标继续移动",abs(after["target"]-goal)<1e-8)
            hidden_presents=after["frame_counts"]["pad_frames"]-small["frame_counts"]["pad_frames"]
            check(f"第 {i+1} 次最小化后仍向隐藏的手柄预览送帧",hidden_presents==0)
            if i==0:parked("floating_only",after)
            opened=request("open")
            check(f"第 {i+1} 次从主菜单打开时更换了窗口",opened["initial_instance"])
            sleep(.15)
            found=bool(u.IsWindowVisible(pad)) and not u.IsIconic(pad)
            check(f"第 {i+1} 次从主菜单找回后原生窗口仍最小化",found)
            if not found:
                restore(pad)  # Keep collecting independent baseline findings.
            until(lambda:request()["frame_counts"]["pad_frames"]>after["frame_counts"]["pad_frames"],
                  "手柄窗口还原后预览未更新")
            check(f"第 {i+1} 次恢复改变原有窗口状态",was_maximized==bool(u.IsZoomed(pad)))
            if not neutral:
                request("release")
            results["cycles"].append(dict(phase_minimized=small["phase"],cleared_input=neutral,
                stable_target=abs(after["target"]-goal)<1e-8,returned_via_menu=found,hidden_presents=hidden_presents,
                started_feedback=before["feedback"],same_instance=opened["initial_instance"],was_maximized=was_maximized))
        drive()
        system(host,0xf020)
        until(lambda:u.IsIconic(host),"所有者主窗口未最小化")
        sleep(.20)
        owner=request()
        owner_neutral=not owner["enabled"] and owner["phase"]=="off" and not owner["timer"]
        check("主窗口最小化后仍控制关节",owner_neutral)
        sleep(.35)
        hidden=request()
        hidden_draws=hidden["frame_counts"]["viewport"]-owner["frame_counts"]["viewport"]
        check("主窗口与工具同时隐去后仍调用三维渲染",hidden_draws==0)
        parked("owner_and_tools",hidden)
        restore(host)
        request("open")
        owner_reopened=not u.IsIconic(pad) and bool(u.IsWindowVisible(pad))
        check("主窗口还原后无法找回手柄窗口",owner_reopened)
        if not owner_reopened:
            restore(pad)
        if not owner_neutral:
            request("release")
        resumed=drive()
        request("release")
        results.update(owner_minimized_input_released=owner_neutral,owner_restore_opened=owner_reopened,
                       owner_hidden_draws=hidden_draws,
                       final_rearm=resumed["phase"],native_probe_count=len(latencies),
                      max_native_probe_ms=max(latencies),transient_reply_read_retries=len(busy))
        desk.finish(host)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app-root",type=Path,default=HERE.parents[1],help="验收指定源快照或解压的便携版")
    parser.add_argument("--project",type=Path,default=Path("V1_B125"),help="V1_B125、V2_J1_J2，或已导入工程的路径")
    parser.add_argument("--cycles",type=int,default=3,help="反复最小化并通过主窗口找回的次数；交替使用普通与最大化窗口")
    parser.add_argument("--dwell-seconds",type=int,default=0,help="可选耐久测试，手柄单独最小化、主工具同时隐藏各保持这么多实际秒")
    parser.add_argument("--report",type=Path)
    parser.add_argument("--worker",type=Path,help=argparse.SUPPRESS)
    args=parser.parse_args()
    if args.cycles<1:
        parser.error("--cycles 需要正整数")
    if args.dwell_seconds<0:
        parser.error("--dwell-seconds 需要非负整数")
    root=args.app_root.resolve()
    source=(args.project if args.project.is_absolute() or args.project.exists() else root/"examples"/args.project).resolve()
    if args.worker:
        try:
            sys.exit(worker(root,source,args.worker))
        except Exception:
            put(args.worker/"error.json",traceback.format_exc())
            raise
    results=dict(root=str(root),failures=[])
    try:
        with TemporaryDirectory(prefix="手柄最小化回归 ") as tmp:
            exercise(root,source,Path(tmp),args.cycles,results,args.dwell_seconds)
    except Exception:
        results["failures"].append(traceback.format_exc())
    output=json.dumps(results,ensure_ascii=False,indent=2)
    if args.report:
        args.report.parent.mkdir(parents=True,exist_ok=True)
        args.report.write_text(output+"\n",encoding="utf8")
    print(output)
    sys.exit(bool(results["failures"]))
