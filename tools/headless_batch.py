"""同时计算多个工程。每个工作进程打开自己的会话，Ctrl+C 在完整物理步之间停止。"""
import argparse
from concurrent.futures import ProcessPoolExecutor,wait
import json
import multiprocessing
import os
from pathlib import Path
import signal
import sys


ROOT = Path(__file__).resolve().parents[1]
if (ROOT/"studio/headless.py").is_file():
    sys.path.insert(0,str(ROOT))


def initialize(cancel):
    global stop
    stop = cancel
    os.environ["MUJOCO_GL"] = "disable"
    signal.signal(signal.SIGINT,signal.SIG_IGN)
    if hasattr(signal,"SIGBREAK"):
        signal.signal(signal.SIGBREAK,signal.SIG_IGN)


def calculate(path,steps):
    from studio.headless import open_project,advance_batch,snapshot,freeze
    if stop.is_set():
        return dict(project=path,completed_steps=0,status="已取消")
    with open_project(path) as arm:
        space=freeze(arm)
        goal=list(space.start)
        lo,hi=space.limits[0]
        endpoint=hi if hi-goal[0] > goal[0]-lo else lo
        goal[0]+=.1*(endpoint-goal[0])
        line=space.line(space.start,goal,samples=31,cancelled=stop)
        completed=0
        if line["cancelled"]:
            status="已取消"
        elif any(p["blocked"] for p in line["samples"]):
            status="几何采样受阻"
        else:
            arm.set_target(space.names[0],goal[0])
            print(f"开始步进 · {Path(path).name}",file=sys.stderr,flush=True)
            completed=advance_batch(arm,steps,cancelled=stop)
            status="完成" if completed==steps else "已取消"
        return dict(project=path,axis=space.names[0],target_rad=goal[0],completed_steps=completed,
                    status=status,feedback=snapshot(arm,space.names))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("projects",nargs="+",type=Path,help="工程目录或 project.json，可重复同一工程")
    parser.add_argument("--steps",type=int,default=1500)
    parser.add_argument("--jobs",type=int,default=2)
    args=parser.parse_args()
    if args.steps<0 or args.jobs<1:
        parser.error("steps 须非负，jobs 须为正整数")
    ctx=multiprocessing.get_context("spawn")
    cancel=ctx.Event()
    interrupted=False
    if hasattr(signal,"SIGBREAK"):
        signal.signal(signal.SIGBREAK,signal.default_int_handler)
    with ProcessPoolExecutor(max_workers=min(args.jobs,len(args.projects)),mp_context=ctx,
                             initializer=initialize,initargs=(cancel,)) as pool:
        runs=[]
        try:
            for path in args.projects:
                runs.append(pool.submit(calculate,str(path.resolve()),args.steps))
            pending=set(runs)
            while pending:
                _,pending=wait(pending,timeout=.1)
        except KeyboardInterrupt:
            interrupted=True
            cancel.set()
        rows=[]
        for path,f in zip(args.projects,runs):
            try:
                rows.append(f.result())
            except Exception as exc:
                rows.append(dict(project=str(path.resolve()),status="失败",error_type=type(exc).__name__,reason=str(exc)))
        rows.extend(dict(project=str(p.resolve()),status="已取消",completed_steps=0) for p in args.projects[len(runs):])
    print(json.dumps(rows,ensure_ascii=False,indent=2))
    if interrupted:
        return 130
    return int(any(row["status"]=="失败" for row in rows))


if __name__=="__main__":
    multiprocessing.freeze_support()
    raise SystemExit(main())
