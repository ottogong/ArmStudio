"""Validate geometric paths and actual fixed-step contacts using real MuJoCo models."""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import xml.etree.ElementTree as ET

import mujoco as mj
import numpy as np

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.collision_planning import CheckedExecution,FrozenScene,plan
from studio.control import Session
from studio.project import Project

EXAMPLE=ROOT/"examples/xy_obstacle"
GOAL={"x":.15,"y":0.}


def trial(folder):
    project=Project.open(EXAMPLE)
    with Session(project) as s:
        q=s.engine.data.qpos.copy()
        f=FrozenScene(s)
        direct=plan(f,GOAL,search=False)
        assert direct.code=="blocked" and direct.hits[0]["contacts"][0]["kind"]=="obstacle"
        route=plan(f,GOAL)
        assert route.code=="detour" and len(route.points)>2 and np.array_equal(q,s.engine.data.qpos)
        assert not s.trajectory_active and s.clock==0
        assert plan(f,dict(GOAL,x=2)).code=="limit"
        assert plan(f,dict(GOAL,x=.075)).code=="goal_collision"
        free=int(s.engine.model.jnt_qposadr[-1])
        s.engine.data.qpos[free:free+7]=[-.06,.075,.017,.70710678,0,0,.70710678]
        mj.mj_forward(s.engine.model,s.engine.data)
        moved=FrozenScene(s)
        moved.pose(moved.high)
        assert np.array_equal(moved.data.qpos[free:free+7],s.engine.data.qpos[free:free+7])
        assert f.stale(s) and "场景物体" in f.stale(s)
        try:
            CheckedExecution(f,route,s)
        except ValueError as exc:
            assert "场景物体" in str(exc)
        else: raise AssertionError("已变化的场景应拒绝执行")
        s.reset()
        e=CheckedExecution(f,route,s)
        while not e.done:e.step()
        assert not e.contacts and e.steps>500
        errors={n:abs(j["value"]-GOAL[n])*1000 for n,j in s.joints().items()}
        assert max(errors.values())<.03
        assert s.engine.data.ncon>0  # Unrelated cube/table support remains present.
        s.reset()
        z=CheckedExecution(f,route,s)
        s.engine.data.qpos[free:free+3]=s.engine.data.site_xpos[f.tip]+[.007,0,0]
        z.step()
        assert z.done and z.contacts[0]["kind"]=="block" and not s.trajectory_active
        actual_hit=z.contacts[0]
        s.reset()
        takeover=CheckedExecution(f,route,s)
        s.start()
        takeover.step()
        assert takeover.done and not s.trajectory_active
        s.reset()
        s.set_target("x",.08)
        assert "命令" in f.stale(s)
        s.reset()
        s.engine.model.geom_size[s.engine.model.geom("barrier").id,0]*=1.2
        assert "模型" in f.stale(s)

    def variant(name,kind):
        p=project.save_as(folder/name)
        table,wall,cube=p.data["scene"]
        if kind=="solid_wall":
            wall["size"][1]=.24
        elif kind=="table":
            table["pos"][2]=.022
        elif kind=="obstacle":
            wall["pos"][0]=-.075
        elif kind=="self":
            path=p.root/p.data["robot"]
            xml=ET.parse(path)
            base=xml.find(".//body[@name='rail_mount']")
            ET.SubElement(base,"geom",name="base_fixture",type="sphere",size=".009",pos="0 0 0")
            xml.write(path,encoding="utf-8")
        p.save()
        return p

    states={}
    for kind in ("table","obstacle","self"):
        with Session(variant(kind,kind)) as other:
            row=plan(FrozenScene(other),GOAL)
            assert row.code=="start_collision" and row.hits[0]["contacts"][0]["kind"]==kind,row
            states[kind]=row.hits[0]["contacts"][0]["pair"]

    with Session(variant("wall","solid_wall")) as other:
        scene=FrozenScene(other)
        limit=plan(scene,GOAL,max_checks=1400)
        assert limit.code=="budget" and limit.checks==1400 and not limit.ok
        polls=0
        def interrupt():
            nonlocal polls
            polls+=1
            return polls>100
        cancel=plan(scene,GOAL,cancelled=interrupt)
        assert cancel.code=="cancelled"
    with Session.load(ROOT/"examples/Arm500_R2") as s:
        scene=FrozenScene(s,["jaw"])
        m=scene.model
        moving=s.engine._joints["jaw"]
        follower=s.engine._joints["jaw_follower"]
        q=scene.start*.7
        scene.pose(q)
        delta=q[0]-scene.start[0]
        assert abs(scene.data.qpos[follower.q]-scene.start_pose[follower.q]-delta)<1e-8

    return dict(source="MuJoCo xy_obstacle fixture",direct_first_hit=direct.hits[0],
                planner=route.code,checks=route.checks,nodes=route.nodes,waypoints_m=route.points,
                dynamics_steps=e.steps,simulated_seconds=e.expected_time,final_error_mm=errors,
                relevant_dynamics_contacts=len(e.contacts),unrelated_cube_table_contact=True,
                injected_dynamic_collision=actual_hit,initial_collision_classification=states,
                full_width_barrier={"barrier_span_mm":240,"allowed_y_span_mm":190,"status":limit.code,"checks":limit.checks},
                cancel=cancel.code,changed_scene_rejected=True,modified_model_rejected=True,changed_targets_rejected=True,
                frozen_free_body_pose_and_quaternion=True,r2_coupled_follower=True)


if __name__=="__main__":
    with TemporaryDirectory() as temp:
        report=trial(Path(temp))
    data=json.dumps(report,ensure_ascii=False,indent=2)
    (ROOT/"evidence/collision-planning.json").write_text(data+"\n",encoding="utf8")
    print(data)
