"""Windows 私有桌面反复操作安装版。另一个进程测所有本进程 HWND 和同态资源。"""
import argparse
import ctypes as ct
from ctypes import wintypes as wt
from hashlib import sha256
import json
from math import ceil
import os
from pathlib import Path
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, perf_counter_ns, sleep
import traceback

HERE = Path(__file__).resolve()
CHECKS = HERE.parent
if str(CHECKS) not in sys.path:
    sys.path.insert(0, str(CHECKS))


def p95(values):
    return round(sorted(values)[ceil(len(values)*.95)-1],2)


def save(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf8")
    tmp.replace(path)


def publish(root, path):
    sys.path.insert(0,str(root))
    from studio.gamepad_exchange import Publisher
    writer=Publisher(path/"个人 V2/input/soak.json")
    while not (path/"publisher-stop").exists():
        mode=max(os.listdir(path/"feed"),default="000-off").split("-")[1]
        if mode!="off":
            try:
                writer.publish({"LX":.55} if mode=="active" else {},mode=="active")
            except PermissionError:
                pass  # Windows transient sharing; the next iteration takes a fresh sample.
        sleep(.023)


def compare_pixels(root):
    import numpy as np
    from studio.control import Session
    from studio.project import Project
    project=Project.open(root/"examples/V2_J1_J2")
    hits=0
    pixels=0
    resized=0
    sizes=[(320,240),(701,303),(195,567),(71,48),(1024,381),(423,1024),(320,240)]
    with Session(project) as active, Session(project) as fresh:
        center,extent=active.engine.framing()
        distance=1.45*np.linalg.norm(extent)
        for i,(w,h) in enumerate(sizes):
            for session in (active,fresh):
                session.set_target("J1",.55+.02*i)
                session.wait(.018)
            if fresh.engine._renderer is not None:
                fresh.engine._renderer.close()
                fresh.engine._renderer=fresh.engine._size=None
            args=(w,h,315+i*4,-40+i,distance,center,i%2==0,True,True)
            previous=active.engine._renderer
            rgb=active.engine.render(*args)
            expected=fresh.engine.render(*args)
            if previous is not None and previous is active.engine._renderer:
                resized+=1
            assert rgb.shape==(h,w,3) and np.array_equal(rgb,expected) and np.ptp(rgb)>50,(w,h)
            pixels+=w*h
            a=active.engine.pick_frame(None,i%2==0)
            b=fresh.engine.pick_frame(None,i%2==0)
            for x,y in ((.5,.5),(.35,.4),(.57,.65),(.62,.42),(.48,.45)):
                p,q=a.hit(x,y),b.hit(x,y)
                assert p==q
                if p:
                    assert np.array_equal(a.world(p),b.world(q))
                    hits+=1
            if i==3:
                camera=next(iter(active.cameras()))
                left,right=(s.capture(camera,True) for s in (active,fresh))
                assert np.array_equal(left["bgr"],right["bgr"]) and np.array_equal(left["depth"],right["depth"],equal_nan=True)
    assert hits and resized==len(sizes)-1
    return dict(sizes=sizes,matched_rgb_pixels=pixels,matched_surface_hits=hits,
                reused_on_resize=resized,interleaved_rgb_depth=True)


def worker(root, path, rounds, pixels):
    sys.path[:0] = [str(root), str(CHECKS)]
    from PySide6 import QtCore as C, QtWidgets as W
    from studio.example_workspace import copy_template
    from studio.gamepad import XInput
    from studio.simulation import Engine
    import studio.ui
    import main as entry
    assert Path(studio.ui.__file__).resolve().is_relative_to(root) and Path(entry.__file__).resolve()==root/"main.py"
    # 本实验只读工程 JSON。屏蔽启动时的真实 XInput 枚举。
    XInput.__init__ = lambda self: setattr(self, "dll", None)
    project = copy_template(root/"examples/V2_J1_J2/project.json", path/"个人 V2")
    script = "scripts/配合窗口操作.py"
    (project.root/script).write_text("import time\narm.set_target('J1', .65)\ntime.sleep(.48)\narm.wait(.08)\nprint('工作台脚本完成')\n", encoding="utf8")
    project.data["scripts"].append(script)
    project.save()
    (path/"feed").mkdir()
    stream=(path/"publisher-output.txt").open("w",encoding="utf8")
    producer=subprocess.Popen([root/"runtime/python.exe","-B","-X","utf8",HERE,"--publish",path,"--root",root],
            cwd=path,stdout=stream,stderr=subprocess.STDOUT,creationflags=subprocess.CREATE_NO_WINDOW)
    u = ct.WinDLL("user32", use_last_error=True)
    u.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    u.IsIconic.argtypes = [wt.HWND]
    counts = dict(minimized_host=0, minimized_pad=0, floated_gamepad=0, floated_chart=0,
                  independent_editors=0, embedded_editor_opens=0, reopened_project=0,
                  grid_at_minimize=0, completed_grid_jobs=0, f5_completions=0, input_loss=0)
    draws = {"first": [], "resize": [], "unchanged": []}
    original_render = Engine.render
    def timed_render(engine, width, height, *args, **kwargs):
        group = "first" if engine._size is None else ("unchanged" if engine._size==(width,height) else "resize")
        began = perf_counter_ns()
        try:
            return original_render(engine, width, height, *args, **kwargs)
        finally:
            draws[group].append((perf_counter_ns()-began)/1e6)
    Engine.render = timed_render
    def wait_for(test, label, timeout=8):
        end = monotonic()+timeout
        while not test():
            if monotonic()>end:
                raise TimeoutError(label)
            yield 20

    def syscommand(widget, minimize):
        hwnd = int(widget.winId())
        assert u.PostMessageW(hwnd, 0x112, 0xf020 if minimize else 0xf120, 0)
        yield from wait_for(lambda:bool(u.IsIconic(hwnd))==minimize, "SC_MINIMIZE/SC_RESTORE")
        if minimize:
            yield 35

    def operations(host):
        from PySide6.QtWidgets import QApplication
        assert QApplication.platformName()=="windows" and host.devicePixelRatioF()>=1.45
        host.resize(990, 680)
        yield 220
        snap = project.root/"input/soak.json"
        def feed(mode):
            directory=path/"feed"
            (directory/f"{len(os.listdir(directory))+1:04}-{mode}").touch()
        def fresh_neutral(seq):
            try:
                frame=json.loads(snap.read_bytes())
                return frame["seq"]>seq and not frame["enable"]
            except (OSError,ValueError):
                return False
        save(path/"ready.json",dict(pid=os.getpid(),backend=QApplication.platformName(),
                                    dpr=host.devicePixelRatioF(),entry=str(Path(entry.__file__).resolve()),
                                    python=sys.executable))
        chart = None
        phase_id = 0
        def stage(label):
            nonlocal phase_id
            phase_id+=1
            (path/f"phase-{phase_id:05}-{label}").touch()
        for n in range(1, rounds+1):
            batch = (n-1)%6==0
            host.workspace.select("observe")
            if batch and n>1:
                stage("reopen-project")
                assert host.open_project(project.root/"project.json")
                counts["reopened_project"]+=1
                yield 100
            host._populate_scripts(script)
            stage("editor-and-pad-docking")
            editor = host.show_tool("editor")
            assert editor.path == project.root/script
            if batch:
                assert editor.isWindow()
                counts["independent_editors"]+=1
            host.workspace.select("program")
            assert host.workspace.embedded(editor)
            counts["embedded_editor_opens"]+=1
            host.workspace.select("observe")
            pad = host.show_tool("gamepad")
            pad.dock_button.click()
            assert host.gamepad_dock.contains(pad)
            yield 24
            pad.dock_button.click()
            assert pad.isWindow() and not host.gamepad_dock.contains(pad)
            counts["floated_gamepad"]+=1
            stage("gamepad-minimize-restore")
            yield from syscommand(pad,True)
            counts["minimized_pad"]+=1
            host.show_tool("gamepad")
            yield from wait_for(lambda:not pad.isMinimized(), "手柄菜单唤回")

            if batch:
                stage("input-loss")
                old=json.loads(snap.read_bytes())["seq"] if snap.exists() else 0
                feed("neutral")
                yield from wait_for(lambda:fresh_neutral(old),"发布进程未送出回中")
                pad.select_replay(snap)
                pad.activateWindow()
                yield 120
                pad.start_button.click()
                yield from wait_for(lambda:pad.jog.phase=="ready", "软件输入未回中")
                feed("active")
                try:
                    yield from wait_for(lambda:pad.jog.phase=="active","软件输入未点动")
                except TimeoutError as exc:
                    raise AssertionError((pad.jog.reason, pad.status.text(), pad.isActiveWindow(), producer.poll())) from exc
                feed("off")
                yield from wait_for(lambda:pad.jog.phase=="off","软件快照掉线后未释放")
                assert not pad.frequency.isActive()
                assert "快照" in pad.jog.reason or "心跳" in pad.jog.reason, pad.jog.reason
                counts["input_loss"]+=1
                stage("f5-update")
                host.workspace.select("program")
                editor.actions["run"].trigger()
                yield from wait_for(lambda:host.runner.active,"F5 未开始")
                yield from wait_for(lambda:host.session.joints()["J1"]["target"]==.65,"F5 目标未生效")
                host.workspace.select("observe")
            chart = host.show_tool("cspace")
            stage("chart-floating-docking")
            chart.setFloating(True)
            yield 25
            assert chart.isFloating()
            counts["floated_chart"]+=1
            chart.setFloating(False)
            chart.raise_()
            yield 28
            if chart.future:
                chart.cancel_map()
            stage("grid-start")
            chart.map_btn.click()
            job = chart.future
            assert job is not None, chart.map_status.text()
            if not job.done():
                counts["grid_at_minimize"]+=1
            stage("host-minimize-restore")
            yield from syscommand(host,True)
            counts["minimized_host"]+=1
            yield from syscommand(host,False)
            chart.close()
            stage("closing-windows")
            yield from wait_for(job.done, "碰撞图任务未收尾")
            counts["completed_grid_jobs"]+=1
            if batch:
                yield from wait_for(lambda:not host.runner.active,"脚本未结束")
                assert host.runner.last_result=="脚本完成" and host.session.joints()["J1"]["target"]==.65
                counts["f5_completions"]+=1
            assert pad.close() and editor.close()
            host.session.pause()
            # 同一观察状态、视区和停靠数量。回到 Qt 主事件循环，让 deleteLater 按正常时序运行。
            yield 140
            save(path/f"point-{n}.json",dict(cycle=n,sim_s=host.session.clock))
            yield from wait_for(lambda:(path/f"ack-{n}").exists(),"资源探针未响应")
        # This diagnostic follows the natural run and cannot lower any measurement above.
        import gc
        collected=gc.collect()
        yield 450
        save(path/"collected.json",dict(python_objects=collected))
        yield from wait_for(lambda:(path/"ack-collected").exists(),"收尾资源探针未响应")
        cost={key:dict(count=len(values),median_ms=round(median(values),2),
                       p95_ms=p95(values),
                       max_ms=round(max(values),2)) for key,values in draws.items() if values}
        pixel_result=compare_pixels(root) if pixels else None
        save(path/"result.json",dict(rounds=rounds,actions=counts,viewport_render=cost,pixel_check=pixel_result))
        assert host.close()
        C.QCoreApplication.quit()

    real_show = studio.ui.MainWindow.show
    def observed_show(host):
        real_show(host)
        events = operations(host)
        def advance():
            try:
                delay=next(events)
            except StopIteration:
                return
            except BaseException:
                save(path/"result.json",dict(error=traceback.format_exc(),actions=counts))
                host.runner.stop()
                host.close()
                C.QCoreApplication.exit(1)
                return
            C.QTimer.singleShot(delay,host,advance)
        C.QTimer.singleShot(100,host,advance)
    studio.ui.MainWindow.show=observed_show
    sys.argv=[str(root/"main.py"),str(project.root/"project.json")]
    try:
        return entry.main()
    finally:
        (path/"publisher-stop").touch()
        try:
            producer.wait(timeout=4)
        except subprocess.TimeoutExpired:
            producer.kill()
            producer.wait(5)
        stream.close()


class Memory(ct.Structure):
    _fields_=[("cb",wt.DWORD),("faults",wt.DWORD)]+[(name,ct.c_size_t) for name in
        ("peak_ws","ws","peak_paged","paged","peak_unpaged","unpaged","pagefile","peak_pagefile","private")]


class Thread(ct.Structure):
    _fields_=[(name,wt.DWORD) for name in ("size","usage","id","pid","base","delta","flags")]


class Observer:
    def __init__(self,desk,pid):
        self.desk,self.pid=desk,pid
        self.u,self.k=desk.user,desk.kernel
        self.u.GetGuiResources.argtypes=[wt.HANDLE,wt.DWORD]
        self.u.GetGuiResources.restype=wt.DWORD
        self.u.IsWindow.argtypes=[wt.HWND]
        self.u.EnumChildWindows.argtypes=[wt.HWND,desk.callback,wt.LPARAM]
        self.u.SendMessageTimeoutW.argtypes=[wt.HWND,wt.UINT,wt.WPARAM,wt.LPARAM,wt.UINT,wt.UINT,ct.POINTER(ct.c_size_t)]
        self.k.GetProcessHandleCount.argtypes=[wt.HANDLE,ct.POINTER(wt.DWORD)]
        self.k.CreateToolhelp32Snapshot.argtypes=[wt.DWORD,wt.DWORD]
        self.k.CreateToolhelp32Snapshot.restype=wt.HANDLE
        for fun in (self.k.Thread32First,self.k.Thread32Next):
            fun.argtypes=[wt.HANDLE,ct.POINTER(Thread)]
        self.mem=ct.WinDLL("psapi",use_last_error=True).GetProcessMemoryInfo
        self.mem.argtypes=[wt.HANDLE,ct.POINTER(Memory),wt.DWORD]
        self.delays=[]
        self.sweeps=[]
        self.phases={}
        self.worst={}
        self.classes={}
        self.hwnds=set()

    def windows(self):
        found=set()
        pid=wt.DWORD()
        def add(h):
            self.u.GetWindowThreadProcessId(h,ct.byref(pid))
            if pid.value==self.pid:
                found.add(h)
        @self.desk.callback
        def child(h,_):
            add(h)
            return True
        @self.desk.callback
        def top(h,_):
            add(h)
            if h in found:
                self.u.EnumChildWindows(h,child,0)
            return True
        self.u.EnumDesktopWindows(self.desk.handle,top,0)
        return found

    def ping(self,stage):
        peak=0
        for h in self.windows():
            name=ct.create_unicode_buffer(128)
            self.u.GetClassNameW(h,name,len(name))
            start=perf_counter_ns()
            result=ct.c_size_t()
            ok=self.u.SendMessageTimeoutW(h,0,0,0,2,1800,ct.byref(result))
            elapsed=(perf_counter_ns()-start)/1e6
            if not ok:
                if self.u.IsWindow(h):
                    raise TimeoutError((name.value,round(elapsed,1),"WM_NULL"))
                continue
            self.delays.append(elapsed)
            peak=max(peak,elapsed)
            if elapsed>self.worst.get("ms",0):
                title=ct.create_unicode_buffer(160)
                self.u.GetWindowTextW(h,title,len(title))
                self.worst=dict(ms=round(elapsed,2),stage=stage,window_class=name.value,title=title.value)
            self.hwnds.add(h)
            self.classes[name.value]=self.classes.get(name.value,0)+1
        if peak:
            self.sweeps.append(peak)
            self.phases[stage]=max(peak,self.phases.get(stage,0))

    def resources(self):
        handles=wt.DWORD()
        assert self.k.GetProcessHandleCount(self.desk.proc,ct.byref(handles))
        info=Memory(cb=ct.sizeof(Memory))
        assert self.mem(self.desk.proc,ct.byref(info),info.cb)
        threads=0
        snap=self.k.CreateToolhelp32Snapshot(4,0)
        assert snap!=ct.c_void_p(-1).value
        try:
            row=Thread(size=ct.sizeof(Thread))
            valid=self.k.Thread32First(snap,ct.byref(row))
            while valid:
                threads+=int(row.pid==self.pid)
                valid=self.k.Thread32Next(snap,ct.byref(row))
        finally:
            self.k.CloseHandle(snap)
        return dict(handles=handles.value, gdi=self.u.GetGuiResources(self.desk.proc,0),
                    user=self.u.GetGuiResources(self.desk.proc,1),threads=threads,hwnds=len(self.windows()),
                    working_MiB=round(info.ws/1048576,2),private_MiB=round(info.private/1048576,2))


def verify(root,rounds,report,pixels):
    from gamepad_minimize import observing_desktop
    from portable_gui_launcher import PrivateDesktop
    from portable_cspace_entry import job_for
    manifest=root/"portable-manifest.json"
    before=sha256(manifest.read_bytes()).hexdigest()
    with TemporaryDirectory(prefix="原生窗口耐久 ") as tmp, PrivateDesktop() as desk, observing_desktop(desk):
        path=Path(tmp)
        env=dict(os.environ,ARMSTUDIO_SETTINGS_DIR=str(path/"隔离设置"),QT_QPA_PLATFORM="windows",
                 QT_SCALE_FACTOR="1.5",PYTHONDONTWRITEBYTECODE="1")
        exe=root/"runtime/pythonw.exe"
        desk.start(exe,["-B","-X","utf8",HERE,"--worker",path,"--root",root,"--rounds",rounds,
                        *(["--pixels"] if pixels else [])],path,env)
        job=job_for(desk.kernel,desk.proc)
        try:
            end=monotonic()+max(70,rounds*5)
            data=None
            monitor=None
            collected=None
            points=[]
            while monotonic()<end:
                if not monitor and (path/"ready.json").exists():
                    source=json.loads((path/"ready.json").read_bytes())
                    assert Path(source["python"]).resolve()==exe
                    monitor=Observer(desk,source["pid"])
                    began=monotonic()
                if monitor:
                    marker=max((name for name in os.listdir(path) if name.startswith("phase-")),default="")
                    if collected is None or not pixels:
                        monitor.ping(marker.split("-",2)[-1] or "startup")
                    n=len(points)+1
                    if (path/f"point-{n}.json").exists():
                        points.append(dict(cycle=n,**monitor.resources()))
                        (path/f"ack-{n}").touch()
                    if collected is None and (path/"collected.json").exists():
                        collected=dict(**json.loads((path/"collected.json").read_bytes()),**monitor.resources())
                        (path/"ack-collected").touch()
                if (path/"result.json").exists():
                    data=json.loads((path/"result.json").read_bytes())
                    break
                if desk.kernel.WaitForSingleObject(desk.proc,0)==0:
                    raise RuntimeError("窗口进程提前退出")
                sleep(.035)
            assert data is not None and not data.get("error"), data
            assert len(points)==rounds and monitor.delays
            assert desk.kernel.WaitForSingleObject(desk.proc,12000)==0
            # JOBOBJECT_BASIC_ACCOUNTING_INFORMATION (four LARGE_INTEGERs then four DWORDs).
            totals=(ct.c_uint64*6)()
            query=desk.kernel.QueryInformationJobObject
            query.argtypes=[wt.HANDLE,ct.c_int,ct.c_void_p,wt.DWORD,ct.c_void_p]
            assert query(job,1,totals,ct.sizeof(totals),None)
            remaining=wt.DWORD.from_buffer(totals,40).value
            assert remaining==0,("退出后仍存活的验收子进程",remaining)
            ordered=sorted(monitor.delays)
            width=min(6,len(points)//2)
            warm=points[width:width*2] if len(points)>=3*width else points[:width]
            last=points[-width:]
            delta={k:round(median(v[k] for v in last)-median(v[k] for v in warm),2)
                   for k in points[0] if k!="cycle"}
            assert sha256(manifest.read_bytes()).hexdigest()==before
            return dict(application_git=json.loads(manifest.read_bytes())["application_git_commit"],
                        candidate_overlay=json.loads((root/"qa-viewport-candidate.json").read_bytes()) if (root/"qa-viewport-candidate.json").exists() else [],
                        simulation_sha256=sha256((root/"studio/simulation.py").read_bytes()).hexdigest(),
                        manifest_sha256=before,device_pixel_ratio=source["dpr"],remaining_job_processes=remaining,
                        interpreter="安装版 runtime/pythonw.exe", entry="安装版 main.py",
                        isolation="私有 Windows 桌面，150%，临时个人 V2 工程；通过 SC_MINIMIZE/SC_RESTORE 模拟任务栏操作",
                        input="本地 JSON 软件输入，屏蔽 XInput DLL。无通知区托盘、实体手柄和真实桌面操作。",
                        **data, wall_s=round(monotonic()-began,2),equivalent_end_of_round=points,
                        final_minus_warmed_median=delta,after_final_gc=collected,
                        wm_null=dict(queries=len(ordered),distinct_hwnds=len(monitor.hwnds),classes=monitor.classes,
                                     sweeps=len(monitor.sweeps),sweep_p95_ms=p95(monitor.sweeps),
                                     stage_max_ms={k:round(v,2) for k,v in monitor.phases.items()},worst=monitor.worst,
                                     p95_ms=p95(ordered),
                                     max_ms=round(ordered[-1],2)))
        except BaseException:
            if report:
                report.parent.mkdir(parents=True,exist_ok=True)
                save(report,dict(error=traceback.format_exc(),partial_cycles=points,
                                 publisher=(path/"publisher-output.txt").read_text("utf8",errors="replace") if (path/"publisher-output.txt").exists() else ""))
            raise
        finally:
            desk.kernel.CloseHandle(job)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root",type=Path,required=True,help="已解压的 ArmStudio 根目录")
    parser.add_argument("--rounds",type=int,default=36)
    parser.add_argument("--pixels",action="store_true",help="检查可调整视口与逐次新建的 RGB、拾取和交错 RGB-D 输出")
    parser.add_argument("--report",type=Path)
    parser.add_argument("--worker",type=Path,help=argparse.SUPPRESS)
    parser.add_argument("--publish",type=Path,help=argparse.SUPPRESS)
    args=parser.parse_args()
    if args.rounds<2:
        parser.error("至少两轮")
    root=args.root.resolve(strict=True)
    if args.publish:
        publish(root,args.publish)
        sys.exit(0)
    if args.worker:
        try:
            sys.exit(worker(root,args.worker,args.rounds,args.pixels))
        except Exception:
            save(args.worker/"result.json",dict(error=traceback.format_exc()))
            sys.exit(1)
    result=verify(root,args.rounds,args.report,args.pixels)
    if args.report:
        args.report.parent.mkdir(parents=True,exist_ok=True)
        save(args.report,result)
    print(json.dumps({k:v for k,v in result.items() if k!="equivalent_end_of_round"},ensure_ascii=True))
