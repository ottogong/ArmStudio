"""用 Windows spawn 真实并发计算两个工程，核对独立取消、重开、输入错误与脚本入口。"""
import argparse
from contextlib import ExitStack
import json
import multiprocessing as mp
from multiprocessing.connection import wait
import os
from pathlib import Path
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter,sleep
from weakref import ref


HERE=Path(__file__).resolve()
ROOT=HERE.parents[1]
sys.path[:0]=[str(ROOT),str(HERE.parent)]


def worker(path,go,cancel,conn,interruptible):
    try:
        from headless_soak import guarded
        api,attempted,_=guarded()
        with api.open_project(path) as arm:
            frozen=api.freeze(arm)
            original=api.snapshot(arm,frozen.names)
            axis=frozen.names[0]
            goal=frozen.start[0]+(-.15 if interruptible else -.2)
            arm.set_target(axis,goal)
            conn.send(("ready",os.getpid()))
            if not go.wait(12):
                raise RuntimeError("两个工程未同时准备就绪")
            ticks=0
            def cancelled():
                nonlocal ticks
                if ticks==200:
                    conn.send(("running",ticks))
                ticks+=1
                return cancel.is_set()
            n=api.advance_batch(arm,50000 if interruptible else 2500,cancelled=cancelled)
            partial=api.snapshot(arm,frozen.names)
            continued=api.advance_batch(arm,17)
            final=api.snapshot(arm,frozen.names)
            raw=ref(arm.engine.model)
        assert raw() is None and arm.clock==final["time_s"]
        assert frozen.point(frozen.start)["xyz"]==original["tip_world_m"]
        assert not attempted and continued==17
        conn.send(("result",dict(name=path.name,pid=os.getpid(),axis=axis,goal=goal,completed=n,
                                 continued=continued,partial=partial,final=final,released=True)))
    except BaseException:
        import traceback
        conn.send(("error",traceback.format_exc()))
    finally:
        conn.close()


def parallel(paths):
    ctx=mp.get_context("spawn")
    events=ctx.Event(),ctx.Event()
    gate=ctx.Event()
    participants=[]
    with ExitStack() as stack:
        for i,path in enumerate(paths):
            recv,send=ctx.Pipe(duplex=False)
            proc=ctx.Process(target=worker,args=(path,gate,events[i],send,i==0))
            proc.start()
            send.close()
            stack.callback(recv.close)
            def finish(p=proc):
                if p.is_alive():
                    p.terminate()
                p.join(3)
                p.close()
            stack.callback(finish)
            participants.append((proc,recv))
        pipes=[recv for _,recv in participants]
        def receive(conn):
            assert conn.poll(20),"工作进程超时"
            kind,value=conn.recv()
            assert kind!="error",value
            return kind,value
        ids=[]
        for conn in pipes:
            kind,pid=receive(conn)
            assert kind=="ready"
            ids.append(pid)
        assert len(set(ids))==2
        gate.set()
        rows={}
        active=pipes.copy()
        start=perf_counter()
        saw=set()
        while active:
            ready=wait(active,20)
            assert ready,"并发批量未响应"
            for conn in ready:
                i=pipes.index(conn)
                kind,row=receive(conn)
                if kind=="running":
                    saw.add(i)
                    if i==0:
                        events[0].set()
                else:
                    assert kind=="result"
                    rows[i]=row
                    active.remove(conn)
        assert saw=={0,1} and events[0].is_set() and not events[1].is_set()
        assert 200<=rows[0]["completed"]<50000 and rows[1]["completed"]==2500
        for proc,_ in participants:
            proc.join(4)
            assert proc.exitcode==0
        return [rows[0],rows[1]],round(perf_counter()-start,3)


def rejected(op,kind,word):
    try:
        op()
    except kind as exc:
        assert word in str(exc),exc
        return str(exc)
    raise AssertionError("操作应该失败："+word)


def api_contract(api,path):
    with api.open_project(path) as arm:
        start=api.snapshot(arm)
        errors=[]
        def surplus():
            yield from ("J1","J2","J1")
            raise AssertionError("超出双轴长度的迭代器无需继续消费")
        for n in (True,-1,float("nan"),3.0):
            errors.append(rejected(lambda:api.advance_batch(arm,n),ValueError,"steps"))
        errors.append(rejected(lambda:api.advance_batch(arm,12,cancelled=1),TypeError,"cancelled"))
        for names in (1,"J1",["J1",["J2"]],["J1","J1"],{"J1","J2"},surplus()):
            errors.append(rejected(lambda:api.freeze(arm,names),ValueError,"names"))
        assert api.advance_batch(arm,20,cancelled=lambda:True)==0
        assert api.advance_steps(arm,0) is None and start==api.snapshot(arm)
        def throws():
            if arm.clock>=.006:
                raise LookupError("用户取消检测异常")
            return False
        rejected(lambda:api.advance_batch(arm,100,cancelled=throws),LookupError,"用户取消")
        assert abs(arm.clock-.006)<1e-14
        shadow=api.freeze(arm)
        with arm.fork() as branch:
            assert not branch.engine.render_enabled
            api.advance_steps(branch,5)
            assert branch.clock>arm.clock
            branch_data=ref(branch.engine.data)
        assert branch_data() is None
        rejected(lambda:api.advance_steps(branch,1),RuntimeError,"已关闭")
        cached=ref(arm.engine),ref(arm.engine.model),ref(arm.engine.data)
    arm.close()
    assert all(r() is None for r in cached)
    for op in (lambda:api.advance_steps(arm,0),lambda:api.snapshot(arm),lambda:api.freeze(arm)):
        rejected(op,RuntimeError,"已关闭")
    assert shadow.point(shadow.start)["xyz"]
    return dict(invalid_inputs=len(errors),completed_before_callback_error=3,
                all_live_resources_released_with_retained_handle=True,frozen_after_close=True,
                fork_released_independently=True)


PROGRAM='''from studio.headless import snapshot
try:
    snapshot(arm)
    bound = "local"
except TypeError as exc:
    assert "本地 Session" in str(exc) and "arm.pose()" in str(exc)
    bound = "remote"
arm.set_target("J1",.8)
arm.wait(.2)
state=arm.state()
print("BATCH_SCRIPT",bound,state["time"],state["joints"]["J1"]["value"],*state["tip"]["pos"])
'''


def console_python():
    exe=Path(sys.executable)
    return str(exe.with_name("python.exe") if exe.name.lower()=="pythonw.exe" else exe)


def invoke(path,args,folder,exit_code=0):
    p=subprocess.run([console_python(),"-B","-X","utf8",str(path),*map(str,args)],cwd=folder,
                     capture_output=True,text=True,encoding="utf8",timeout=40,
                     creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
    assert p.returncode==exit_code,(p.stdout[-1000:],p.stderr[-1500:])
    return p.stdout


def break_demo(paths):
    # 本辅助进程拥有独立的隐藏控制台，CTRL_BREAK 只定向发给刚创建的演示进程组。
    cmd=[console_python(),"-B","-X","utf8",str(ROOT/"tools/headless_batch.py"),*map(str,paths),"--steps","60000"]
    proc=subprocess.Popen(cmd,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,encoding="utf8",
                          creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
    try:
        started=[proc.stderr.readline().strip() for _ in paths]
        assert all("开始步进" in v for v in started),started
        sleep(.06)
        start=perf_counter()
        os.kill(proc.pid,signal.CTRL_BREAK_EVENT)
        out,err=proc.communicate(timeout=15)
        assert proc.returncode==130,(proc.returncode,out,err)
        rows=json.loads(out)
        assert all(r["status"]=="已取消" and 0<r["completed_steps"]<60000 for r in rows),rows
        return dict(exit=proc.returncode,completed_steps=[r["completed_steps"] for r in rows],
                    wall_until_exit_s=round(perf_counter()-start,3))
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


def run(folder):
    from headless_soak import project_signature,guarded
    api,attempted,_=guarded()
    from studio.example_workspace import copy_template
    paths=[copy_template(ROOT/"examples"/name,folder/name).root for name in ("V2_J1_J2","bench")]
    before=[project_signature(p) for p in paths]
    # 在同一进程中分别重算并与子进程每一个实际完成物理步的最终反馈相比较。
    parallel_rows,wall=parallel(paths)
    for path,row in zip(paths,parallel_rows):
        with api.open_project(path) as arm:
            axes=api.freeze(arm).names
            arm.set_target(row["axis"],row["goal"])
            api.advance_steps(arm,row["completed"])
            assert api.snapshot(arm,axes)==row["partial"]
            api.advance_steps(arm,row["continued"])
            assert api.snapshot(arm,axes)==row["final"]
    contract=api_contract(api,paths[0])
    invalid=folder/"坏工程"
    invalid.mkdir()
    for bad,term in (([],"JSON 对象"),({"format_version":1},"units")):
        (invalid/"project.json").write_text(json.dumps(bad),"utf8")
        rejected(lambda:api.open_project(invalid),ValueError,term)
    demo=json.loads(invoke(ROOT/"tools/headless_batch.py",[*paths,paths[0],"--steps","125","--jobs","3"],folder))
    assert all(r["completed_steps"]==125 and r["status"]=="完成" for r in demo),demo
    assert demo[0]==demo[2]
    mixed=json.loads(invoke(ROOT/"tools/headless_batch.py",[invalid,paths[1],"--steps","125"],folder,1))
    assert mixed[0]["status"]=="失败" and "units" in mixed[0]["reason"] and mixed[1]==demo[1]
    target=folder/"终端中止.json"
    si=subprocess.STARTUPINFO()
    si.dwFlags|=subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow=subprocess.SW_HIDE
    probe=subprocess.run([console_python(),"-B","-X","utf8",str(HERE),"--interrupt",*map(str,paths),"--report",str(target)],
                   cwd=folder,creationflags=subprocess.CREATE_NEW_CONSOLE,startupinfo=si,
                   timeout=30,capture_output=True,text=True,encoding="utf8")
    assert probe.returncode==0,(probe.returncode,probe.stderr[-1600:])
    ctrl_break=json.loads(target.read_text("utf8"))
    assert before==[project_signature(p) for p in paths]
    script=paths[0]/"scripts/边界.py"
    script.write_text(PROGRAM,"utf8")
    cases={}
    for name,opts in (("script",[]),("record",["--record"])):
        logs=invoke(ROOT/"main.py",[paths[0],"--no-render","--script","scripts/边界.py",*opts],folder)
        line=next(v for v in logs.splitlines() if "BATCH_SCRIPT " in v)
        bound,*fields=line.split("BATCH_SCRIPT ",1)[1].split()
        cases[name]=(bound,list(map(float,fields)))
    assert cases["script"][0]=="local" and cases["record"][0]=="remote"
    assert cases["script"][1]==cases["record"][1]
    assert not attempted
    return dict(parallel=parallel_rows,wall_s=wall,serial_exact=True,api=contract,
                manifest_errors=2,untouched_projects=before,script_entry=cases,
                example_projects_completed=[r["completed_steps"] for r in demo],windows_console_break=ctrl_break,
                same_project_concurrent_exact=True,mixed_valid_output_preserved=True)


if __name__=="__main__":
    mp.freeze_support()
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report",type=Path)
    parser.add_argument("--interrupt",nargs=2,type=Path,help=argparse.SUPPRESS)
    args=parser.parse_args()
    os.environ.update(MUJOCO_GL="disable",DISPLAY="",PYTHONIOENCODING="utf8")
    if args.interrupt:
        results=break_demo(args.interrupt)
    else:
        with TemporaryDirectory(prefix="批量并发 中文 ") as tmp:
            results=run(Path(tmp))
    text=json.dumps(results,ensure_ascii=False,indent=2)
    if args.report:
        args.report.write_text(text+"\n","utf8")
    print(text)
