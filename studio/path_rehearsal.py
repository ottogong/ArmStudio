"""在现场的独立动力学副本中逐步执行同一条已检查路径。"""
from dataclasses import dataclass, replace
from datetime import datetime
import os
from pathlib import Path
from uuid import uuid4

import numpy as np

from .collision_planning import CheckedExecution, FrozenScene
from .motion_replay import start_metadata
from .teach import sample_fields, write_event


@dataclass
class Rehearsal:
    log: Path
    status: str
    message: str
    steps: int
    start: float
    end: float
    max_error: dict
    tip_error_mm: float
    contacts: list


def prepare(session,scene,plan):
    if not plan.ok or plan.scene is not scene or session.status not in ("paused","stopped") or session.trajectory_active:
        raise ValueError("请从暂停的现场试算一条通过几何检查的路径")
    reason=scene.stale(session)
    if reason:
        raise ValueError(reason)
    return session.fork()


def rehearse(shadow,plan,cancelled=lambda:False):
    names=plan.scene.names
    scene=FrozenScene(shadow,names)
    run=CheckedExecution(scene,replace(plan,scene=scene),shadow)
    folder=shadow.project.root/"runs"
    folder.mkdir(exist_ok=True)
    name=datetime.now().strftime("%Y%m%d-%H%M%S")+"-rehearsal-"+uuid4().hex[:10]
    target=folder/(name+".jsonl")
    temporary=folder/(name+".partial")
    start=shadow.clock
    goal=scene.pose([run.goal[n] for n in names])
    peaks={n:0. for n in names}
    interval=max(1,round(.05/shadow.dt))
    try:
        with temporary.open("x",encoding="utf8") as stream:
            write_event(stream,start,"start",script="路径动力学试跑",source="path_rehearsal",
                        planned_points=plan.points,axes=names,**start_metadata(shadow.engine,target))
            write_event(stream,start,"sample",**sample_fields(shadow))
            while not run.done:
                if cancelled():
                    raise InterruptedError("已中止副本试跑")
                run.step()
                for n in names:
                    j=scene.joints[n]
                    # CheckedExecution 碰撞后立即把目标保持在反馈，取本步实际发送的目标。
                    cmd = run.step_targets[n]
                    peaks[n]=max(peaks[n],abs(cmd-float(shadow.engine.data.qpos[j.q])))
                if run.steps%interval==0 or run.done:
                    write_event(stream,shadow.clock,"sample",**sample_fields(shadow))
            status = "contact" if run.contacts else ("complete" if shadow.clock>=run.hold_until else "interrupted")
            tip_error=1000*float(np.linalg.norm(shadow.engine.data.site_xpos[scene.tip]-goal))
            write_event(stream,shadow.clock,"rehearsal",status=status,max_abs_target_error=peaks,
                        last_step_targets=run.step_targets,tip_error_mm=tip_error,
                        physics_steps=run.steps,contacts=run.contacts)
            write_event(stream,shadow.clock,"end",result="路径试跑完成" if status=="complete" else run.message)
        os.replace(temporary,target)
    finally:
        temporary.unlink(missing_ok=True)
    return Rehearsal(target,status,run.message,run.steps,start,shadow.clock,peaks,tip_error,run.contacts)
