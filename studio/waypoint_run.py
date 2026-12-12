"""无渲染逐步试走用户保存的关节路点。外部程序可订阅同一批 JSON 事件。"""
import argparse
from contextlib import ExitStack
import json
from math import isfinite
import os
from pathlib import Path
import signal
import sys
from uuid import uuid4


def stream_waypoints(session, path, emit, *, settle_s=.35, cancelled=None, max_steps=None, timeout=None):
    """在现场副本运行；同步 emit(start)、每步 emit(sample)、完整结束时 emit(end) 并返回 end。

    path 相对工程或为绝对文件。取消抛 InterruptedError；预算不足、物理错误不会送出 end。
    """
    from .motion_timing import fixed_steps
    from .motion_trial import trial
    from .waypoints import Plan

    if not callable(emit):
        raise TypeError("emit 须为接收一个事件字典的函数")
    stop=cancelled if callable(cancelled) else getattr(cancelled,"is_set",None)
    if cancelled is not None and not callable(stop):
        raise TypeError("cancelled 须为 Event 或无参数的取消函数")
    if (type(settle_s) not in (int,float) or not isfinite(settle_s) or settle_s<0
            or max_steps is not None and (type(max_steps) is not int or max_steps<1)
            or timeout is not None and (type(timeout) not in (int,float) or not isfinite(timeout) or timeout<=0)):
        raise ValueError("收尾时间须为非负有限秒数，可选的整数步数及秒数预算须为正")
    if stop and stop():
        raise InterruptedError("已取消路点试走")
    path=session.project.root/Path(path)
    plan,digest=Plan.load(path,session.waypoint_model())
    with session.fork() as shadow:
        start={n:j["target"] for n,j in shadow.joints().items() if j["target"] is not None}
        times=[t for t,_ in plan.timed(start)]
        final_step=fixed_steps(times[-1],shadow.dt)
        engine=shadow.engine
        units={n:"rad" if j.kind=="hinge" else "m" for n,j in engine._joints.items()}
        emit(dict(event="start",format="armstudio.waypoint-trial/v1",waypoints=path.name,
                  waypoints_sha256=digest,model=plan.model,teaching_origin=plan.origin,
                  start_sim_s=float(engine.data.time),dt_s=shadow.dt,settle_s=settle_s,
                  requested_waypoint_s=[t for t,_ in plan.points],effective_waypoint_s=times,
                  command_end_step=final_step,drives=list(start),joint_units=units,
                  tip_frame="world",tip_unit="m",contact_force_unit="N"))

        def original(sample):
            phase="initial" if sample.step==0 else "motion" if sample.step<=final_step else "settle"
            emit(dict(event="sample",step=sample.step,time_s=sample.time,sim_s=float(engine.data.time),
                      phase=phase,targets=dict(sample.targets),feedback=dict(sample.feedback),
                      tip_world_m=list(sample.tip),target_tip_world_m=list(sample.target_tip),
                      contacts=engine.contact_points()))

        result=trial(shadow,plan.points,limits=plan.limits,settle_s=settle_s,
                     max_steps=max_steps,timeout=timeout,max_samples=6,
                     cancelled=stop or (lambda:False),on_sample=original)
        if result.code=="cancelled" or stop and stop():
            raise InterruptedError("已取消路点试走")
        if not result.complete:
            raise RuntimeError(result.message)
        end=dict(event="end",code=result.code,ok=result.ok,complete=True,steps=result.steps,
                 samples=result.steps+1,elapsed_s=result.elapsed,command_duration_s=result.duration,
                 first_robot_contact=result.first_hit,first_joint_limit=result.first_limit,
                 peak_joint_error=result.peak_joint_error,peak_tip_error_m=result.peak_tip_error,
                 command_end_error_m=result.command_end_error,end_error_m=result.end_error)
        emit(end)
        return end


def export_waypoints(session,path,output,**options):
    """逐行写 UTF-8 JSONL；全部成功才发布至指定的新文件。"""
    dest=Path(output).expanduser().resolve()
    if dest.exists():
        raise FileExistsError(f"结果文件已存在，请另选名称 · {dest}")
    dest.parent.mkdir(parents=True,exist_ok=True)
    stage=dest.with_name(".armstudio-waypoints-"+uuid4().hex+".tmp")
    out=stage.open("x",encoding="utf8",newline="\n")
    try:
        with out:
            def write(event):
                out.write(json.dumps(event,ensure_ascii=False,allow_nan=False,separators=(",",":"))+"\n")
            end=stream_waypoints(session,path,write,**options)
        if os.name=="nt":
            stage.rename(dest)  # On Windows rename refuses a concurrent writer's existing file.
        else:
            os.link(stage,dest)
        return end
    finally:
        stage.unlink(missing_ok=True)


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project",type=Path,help="实际要试走的工程目录或 project.json")
    parser.add_argument("waypoints",type=Path,help="相对工程或绝对的 .waypoints.json")
    parser.add_argument("--output",type=Path,required=True,help="保存原始逐步结果的新 JSONL 文件")
    parser.add_argument("--from-checkpoint",type=Path,help="以相对工程或绝对 .armstate 恢复起始现场")
    parser.add_argument("--settle",type=float,default=.35,help="最后指令后的稳定时间，秒，默认 0.35")
    parser.add_argument("--max-steps",type=int,help="可选物理步数预算")
    parser.add_argument("--timeout",type=float,help="可选试走墙钟预算，秒")
    parser.add_argument("--cancel-file",type=Path,help="指定文件出现时取消")
    args=parser.parse_args(argv)
    os.environ["MUJOCO_GL"]="disable"
    os.environ["ARMSTUDIO_NO_RENDER"]="1"
    from .headless import open_project
    try:
        with ExitStack() as clean:
            if hasattr(signal,"SIGBREAK"):
                old=signal.signal(signal.SIGBREAK,signal.default_int_handler)
                clean.callback(signal.signal,signal.SIGBREAK,old)
            session=clean.enter_context(open_project(args.project))
            if args.from_checkpoint is not None:
                from .checkpoint import open_checkpoint
                session=clean.enter_context(open_checkpoint(session,session.project.root/args.from_checkpoint))
            end=export_waypoints(session,args.waypoints,args.output,settle_s=args.settle,
                                 max_steps=args.max_steps,timeout=args.timeout,
                                 cancelled=args.cancel_file.exists if args.cancel_file else None)
    except (InterruptedError,KeyboardInterrupt):
        print("已取消路点试走",file=sys.stderr)
        return 130
    except MemoryError:
        print("内存不足，路点试走未完成",file=sys.stderr)
        return 2
    except (OSError,ValueError,RuntimeError,ArithmeticError) as exc:
        print(f"路点试走未完成 · {exc}",file=sys.stderr)
        return 2
    print(json.dumps(end,ensure_ascii=False,allow_nan=False))
    return 0


if __name__=="__main__":
    raise SystemExit(main())
