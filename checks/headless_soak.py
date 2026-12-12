"""两个独立 Windows 进程实跑 V2 裸臂，核对连续动力学、重置、重新打开与资源趋势。"""
import argparse
import ctypes as ct
from ctypes import wintypes as wt
import gc
from hashlib import file_digest, sha256
import json
from math import cos, degrees, dist, radians, sin
import os
from pathlib import Path
import platform
import statistics
from struct import Struct
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter
from weakref import ref


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
GOALS = [(48,67),(-18,110),(62,82),(15,128),(35,55),(30,95)]
PER_GOAL = 3
SAMPLE_S = .25
EPISODE_S = len(GOALS)*PER_GOAL
SAMPLE = Struct("<10d2I")


class Memory(ct.Structure):
    _fields_ = [("cb",wt.DWORD),("page_faults",wt.DWORD)] + [
        (n,ct.c_size_t) for n in ("peak","rss","paged_peak","paged","nonpaged_peak","nonpaged",
                                 "commit","commit_peak","private")]


class ThreadEntry(ct.Structure):
    _fields_ = [(n,wt.DWORD) for n in ("size","count","thread","pid","base","delta","flags")]


def resources():
    kernel = ct.windll.kernel32
    proc = wt.HANDLE(-1)
    mem = Memory(cb=ct.sizeof(Memory))
    handles = wt.DWORD()
    if (not ct.windll.psapi.GetProcessMemoryInfo(proc,ct.byref(mem),mem.cb)
            or not kernel.GetProcessHandleCount(proc,ct.byref(handles))):
        raise ct.WinError()
    kernel.CreateToolhelp32Snapshot.restype = wt.HANDLE
    snapshot = wt.HANDLE(kernel.CreateToolhelp32Snapshot(4,0))  # TH32CS_SNAPTHREAD
    if snapshot.value == wt.HANDLE(-1).value:
        raise ct.WinError()
    try:
        thread = ThreadEntry(size=ct.sizeof(ThreadEntry))
        ok = kernel.Thread32First(snapshot,ct.byref(thread))
        if not ok:
            raise ct.WinError()
        threads = 0
        while ok:
            threads += (thread.pid==os.getpid())
            ok = kernel.Thread32Next(snapshot,ct.byref(thread))
    finally:
        kernel.CloseHandle(snapshot)
    assert threads >= 1
    return dict(rss_mib=round(mem.rss/2**20,3), private_mib=round(mem.private/2**20,3),
                peak_rss_mib=round(mem.peak/2**20,3),handles=handles.value,native_threads=threads)


def guarded():
    attempted = []
    def deny(name):
        attempted.append(name)
        raise RuntimeError("无渲染验收出现图形调用 "+name)
    class Gate:
        def find_spec(self, name, *_):
            if name.split(".")[0] in {"cv2","PySide6","shiboken6","OpenGL","glfw"}:
                deny(name)
            return None
    sys.meta_path.insert(0,Gate())
    # On Windows a spawned interpreter can drop empty environment variables.
    assert os.environ["MUJOCO_GL"]=="disable" and not os.environ.get("DISPLAY")
    from studio import headless
    assert "mujoco" not in sys.modules
    import mujoco as mj
    for name in ("Renderer","GLContext","MjrContext","mjr_render"):
        setattr(mj,name,lambda *a,_name=name,**kw:deny(_name))
    classic = sys.modules.get("mujoco.rendering.classic.renderer")
    if classic is not None:
        classic.Renderer = mj.Renderer
    return headless,attempted,mj.__version__


def measured_run(api,arm,seconds,minute_rows=None):
    digest = sha256()
    extrema = [[180,-180],[180,-180]]
    actuations = 0
    worst_fk = drift = sensor_age = 0.
    assert arm.clock==0 and arm.dt==.002 and not arm.engine.render_enabled
    assert arm.transmission()["enabled"] and arm.transmission()["payload_kg"]==0
    start = last = perf_counter()
    prefix = None
    count = round(seconds/SAMPLE_S)
    for i in range(count):
        if i % round(PER_GOAL/SAMPLE_S) == 0:
            pair = GOALS[actuations%len(GOALS)]
            arm.set_target("J1",radians(pair[0]))
            arm.set_target("J2",radians(pair[1]))
            actuations += 1
        api.advance_steps(arm,round(SAMPLE_S/arm.dt))
        pose = api.snapshot(arm)
        j1,j2 = (pose["joints_rad"][n] for n in ("J1","J2"))
        ref_tip = [.30*cos(j1)+.25*cos(j1+j2), -.15+.30*sin(j1)+.25*sin(j1+j2), .12]
        xyz = pose["tip_world_m"]
        worst_fk = max(worst_fk,dist(ref_tip,xyz))
        t = (i+1)*SAMPLE_S
        measured = pose["time_s"]
        drift = max(drift,abs(t-measured),abs(t-arm.clock))
        for bounds,q in zip(extrema,(j1,j2)):
            bounds[0] = min(bounds[0],degrees(q))
            bounds[1] = max(bounds[1],degrees(q))
        sensors = arm.sensors()
        a,b = sensors["J1_MT6701"], sensors["J2_MT6701"]
        assert 0<=a["raw_count"]<16384 and 0<=b["raw_count"]<16384
        sensor_age = max(sensor_age,measured-a["time"],measured-b["time"])
        digest.update(SAMPLE.pack(measured,j1,j2,*xyz,sensors["J1_velocity"]["value"],
                                  sensors["J2_velocity"]["value"],a["time"],b["time"],a["raw_count"],b["raw_count"]))
        if t==EPISODE_S:
            prefix = digest.hexdigest()
        if minute_rows is not None and t%60==0:
            now = perf_counter()
            minute_rows.append(dict(sim_min=int(t/60),wall_s=round(now-last,4),
                                    realtime_factor=round(60/(now-last),2),sha256=digest.hexdigest(),**resources()))
            last = now
    assert drift<arm.dt/100 and worst_fk<1e-8 and sensor_age<=.010001,(drift,worst_fk,sensor_age)
    assert all(hi-lo>40 for lo,hi in extrema),extrema
    return dict(seconds=seconds,physics_steps=round(seconds/arm.dt),wall_s=round(perf_counter()-start,3),
                actuations=actuations,samples=count,sha256=digest.hexdigest(),episode_sha256=prefix,
                max_clock_error_s=drift,max_analytic_tip_error_m=worst_fk,max_encoder_age_s=sensor_age,
                measured_range_deg=extrema)


def retained_recorder(api,project,*,failed=False):
    """只保留 recorder 可维持正在使用的会话；明确关闭以后仍可查看其记录位置。"""
    def acquire():
        arm=api.open_project(project)
        return arm.teach,ref(arm)
    recorder,owner=acquire()
    arm=owner()
    assert arm is not None and recorder.session is arm
    recording=recorder.start()
    api.advance_steps(arm,12)
    if failed:
        def fail(*args,**kw):
            raise OSError("验收注入的示教写入失败")
        recorder._event=fail
    try:
        arm.close()
    except OSError as exc:
        assert failed and "验收注入" in str(exc)
    else:
        assert not failed
        arm.close()
    assert not recorder.active and recorder.session.clock==arm.clock and recorder.last_record==recording
    del arm
    assert owner() is None
    renamed=recording.with_suffix(".closed")
    recording.rename(renamed)
    last=json.loads(renamed.read_text("utf8").splitlines()[-1])
    assert (last["event"]=="end") != failed


def worker(project,minutes,rounds,baseline):
    api,attempted,version = guarded()
    history=[]
    refs=[]
    short=[]
    def fresh():
        with api.open_project(project) as arm:
            refs.append(ref(arm))
            return measured_run(api,arm,EPISODE_S)
    before=resources()
    with api.open_project(project) as arm:
        opened=resources()
        long=measured_run(api,arm,60*minutes,history)
        for _ in range(rounds):
            arm.reset()
            short.append(measured_run(api,arm,EPISODE_S)["sha256"])
    del arm
    reopen=[]
    for i in range(rounds):
        short.append(fresh()["sha256"])
        reopen.append(dict(closed=i+1,session_refs_alive=sum(r() is not None for r in refs),**resources()))
    gc.collect()
    after_gc=dict(session_refs_alive=sum(r() is not None for r in refs),**resources())
    assert not attempted and not after_gc["session_refs_alive"]
    if not baseline:
        assert all(row["session_refs_alive"]==0 for row in reopen),reopen
        # 写盘失败夹具用另一份工程。长期批量计算本身须保持整个个人工程原字节。
        from studio.example_workspace import copy_template
        with TemporaryDirectory(prefix="示教收尾 ") as tmp:
            scratch=copy_template(project,Path(tmp)/"V2").root
            retained_recorder(api,scratch)
            retained_recorder(api,scratch,failed=True)
    assert all(s==long["episode_sha256"] for s in short)
    assert not attempted
    steady=history[1:]
    fields=("rss_mib","private_mib","handles","native_threads")
    return dict(pid=os.getpid(),python=platform.python_version(),mujoco=version,windows=platform.platform(),
                processor=platform.processor(),no_graphics_calls=not attempted,initial=before,opened=opened,
                long=long,minutes=history,steady_realtime_factor_median=statistics.median(r["realtime_factor"] for r in steady),
                first_minute_change={k:round(history[0][k]-opened[k],3) for k in fields},
                steady_ranges={k:[min(row[k] for row in steady),max(row[k] for row in steady)] for k in fields},
                steady_first_to_last={k:round(steady[-1][k]-steady[0][k],3) for k in fields},
                reset_episodes=rounds, fresh_episodes=rounds, short_samples_each=round(EPISODE_S/SAMPLE_S),
                fresh_closes=reopen,after_gc=after_gc,recorder_close_error_tested=not baseline)


def project_signature(root):
    digest=sha256()
    files=sorted(p for p in root.rglob("*") if p.is_file())
    for p in files:
        digest.update(p.relative_to(root).as_posix().encode("utf8")+b"\0")
        with p.open("rb") as f:
            digest.update(file_digest(f,"sha256").digest())
    return dict(files=len(files),sha256=digest.hexdigest())


def main(args):
    from studio.example_workspace import copy_template
    with TemporaryDirectory(prefix="只计算 长期批量 ") as tmp:
        folder=Path(tmp)
        project=copy_template(ROOT/"examples/V2_J1_J2",folder/"零负载 V2").root
        initial=project_signature(project)
        results=[]
        for pass_no in range(2):
            target=folder/f"{pass_no}.json"
            cmd=[sys.executable,"-B","-X","utf8",str(Path(__file__).resolve()),"--worker",str(project),
                 "--minutes",str(args.minutes),"--rounds",str(args.rounds),"--report",str(target)]
            if args.baseline:
                cmd.append("--baseline")
            env=dict(os.environ,MUJOCO_GL="disable",DISPLAY="",PYTHONIOENCODING="utf8",
                     ARMSTUDIO_SETTINGS_DIR=str(folder/"设置"))
            print(f"第 {pass_no+1} 个独立进程 · 连续 {args.minutes} 仿真分钟",flush=True)
            subprocess.run(cmd,cwd=folder,env=env,check=True,timeout=max(120,args.minutes*24+args.rounds*8),
                           creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
            results.append(json.loads(target.read_text("utf8")))
        assert initial==project_signature(project),"只计算期间工程文件发生变化"
    a,b=results
    assert a["pid"]!=b["pid"]
    assert [r["sha256"] for r in a["minutes"]]==[r["sha256"] for r in b["minutes"]]
    assert a["long"]["sha256"]==b["long"]["sha256"]
    return dict(project="V2_J1_J2",payload_kg=0,dt_s=.002,goal_deg=GOALS,
                target_every_s=PER_GOAL,feedback_every_s=SAMPLE_S,sha_sample_format=SAMPLE.format,
                hash_fields=["time","J1","J2","tip_x","tip_y","tip_z","J1_velocity","J2_velocity",
                             "J1_encoder_time","J2_encoder_time","J1_raw_count","J2_raw_count"],
                unchanged_project=initial,matched_every_minute=True,processes=results)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--minutes",type=int,default=30,help="每个独立进程的连续仿真分钟数，至少两分钟")
    parser.add_argument("--rounds",type=int,default=12,help="每进程的复位回合数，同样数量的关闭重开回合")
    parser.add_argument("--worker",type=Path,help=argparse.SUPPRESS)
    parser.add_argument("--baseline",action="store_true",help="复查旧版资源曲线，跳过及时回收的新增断言")
    parser.add_argument("--report",type=Path)
    args=parser.parse_args()
    if args.minutes<2 or args.rounds<1:
        parser.error("分钟数至少为 2，短回合数至少为 1")
    result=worker(args.worker,args.minutes,args.rounds,args.baseline) if args.worker else main(args)
    body=json.dumps(result,ensure_ascii=False,indent=2)
    if args.report:
        args.report.write_text(body+"\n","utf8")
    else:
        print(body)
