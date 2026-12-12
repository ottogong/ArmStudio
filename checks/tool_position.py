"""Exercise frozen XYZ / object-offset targets, nonlinear branches, rank and physical execution."""
from math import dist
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import xml.etree.ElementTree as ET

import mujoco as mj
import numpy as np

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.control import Session
from studio.project import Project
from studio.collision_planning import CheckedExecution,FrozenScene
from studio.tool_position import plan_tool,world_goal


def solve(folder):
    with Session.load(ROOT/"examples/bench") as s:
        f=FrozenScene(s)
        q=s.engine.data.qpos.copy()
        goal=world_goal(f,[-.035,-.075,0],"cube")
        arm=plan_tool(f,goal)
        assert arm.ok and arm.ik.residual<.0004 and len(arm.ik.solutions)>=2
        assert np.array_equal(s.engine.data.qpos,q)
        assert arm.ik.fixed_axes==[2] and arm.ik.rank==1
        z=plan_tool(f,goal+[0,0,.02])
        assert z.code=="unreachable" and "Z" in z.message and .01999<=z.ik.residual<=.0201
        far=plan_tool(f,[.35,.1,f.tip_start[2]])
        assert far.code=="ik_failed" and far.ik.residual>.15
        col=plan_tool(f,world_goal(f,[0,0,0],"cube"),search=False)
        assert col.code=="goal_collision" and col.ik.code=="solved" and col.hits
        observer=CheckedExecution(f,arm,s)
        while not observer.done:observer.step()
        assert observer.tip_error_m<.0007 and not observer.contacts
        fk=dist(s.pose()["pos"],goal)
        assert abs(observer.tip_error_m-fk)<1e-12

    with Session.load(ROOT/"examples/Arm500_R2") as s:
        f=FrozenScene(s)
        goal2=world_goal(f,[0,.08,-.004],"cube")
        cube_go=plan_tool(f,goal2)
        assert cube_go.ok and cube_go.ik.names==["J1","J2","J3"] and "jaw" not in cube_go.ik.names
        across=plan_tool(f,world_goal(f,[0,0,-.004],"cube"),search=False)
        assert across.code=="blocked" and any("cube" in c["pair"] for h in across.hits for c in h["contacts"])
        no_height=plan_tool(f,world_goal(f,[0,0,0],"cube"))
        assert no_height.code=="unreachable" and abs(no_height.ik.residual-.004)<1e-5
        polls=0
        def stop():
            nonlocal polls
            polls+=1
            return polls>2
        assert plan_tool(f,goal2,cancelled=stop).code=="cancelled"
        executed=CheckedExecution(f,cube_go,s)
        while not executed.done:executed.step()
        assert not executed.contacts and executed.tip_error_m<.0005
        s.reset()
        qfree=s.engine.model.jnt_qposadr[-1]
        s.engine.data.qpos[qfree]+=.012
        mj.mj_forward(s.engine.model,s.engine.data)
        f2=FrozenScene(s)
        moved=world_goal(f2,[0,.08,-.004],"cube")
        assert np.allclose(moved-goal2,[.012,0,0]) and np.allclose(world_goal(f,[0,.08,-.004],"cube"),goal2)
        assert f.stale(s)
    # Nonplanar three-slide fixture. Strict XYZ constraints include a 120 mm upward-travel limit.
    project=Project.open(ROOT/"examples/xy_obstacle").save_as(folder/"three_axes")
    xml_path=project.root/project.data["robot"]
    doc=ET.parse(xml_path)
    body=doc.find(".//body[@name='tool_y']")
    ET.SubElement(body,"joint",name="z",type="slide",axis="0 0 1",range="-.012 .12",damping="5")
    ET.SubElement(doc.find("actuator"),"position",name="z_drive",joint="z",kp="450",ctrlrange="-.012 .12")
    doc.write(xml_path,encoding="utf-8")
    with Session(project) as s:
        f=FrozenScene(s)
        inclined=world_goal(f,[.032,.050,.085],"barrier")
        route=plan_tool(f,inclined)
        assert route.ok and route.ik.rank==3 and route.ik.fixed_axes==[] and route.ik.residual<.0004
        outer=plan_tool(f,[inclined[0],inclined[1],.19])
        assert outer.code=="ik_failed" and .0379<outer.ik.residual<.0382
        locked=FrozenScene(s,["x","y"])
        assert plan_tool(locked,inclined).code=="unreachable"
    return dict(bench=dict(initial_translation_rank=1,position_joints=arm.ik.names,
                 ik_branches=len(arm.ik.solutions),position_residual_mm=arm.ik.residual*1000,
                 actual_tip_error_mm=fk*1000,physical_steps=observer.steps,
                 fixed_Z_rejected_mm=z.ik.residual*1000,outside_reach_residual_mm=far.ik.residual*1000,
                 goal_collision=col.hits[0]["contacts"][0]["pair"]),
                r2=dict(reference="cube",offset_world_mm=[0,80,-4],world_goal_mm=(goal2*1000).tolist(),
                  position_residual_mm=cube_go.ik.residual*1000,solved_joints=cube_go.ik.names,
                  physical_steps=executed.steps,actual_tip_error_mm=executed.tip_error_m*1000,
                  no_offset_height_error_mm=no_height.ik.residual*1000,
                  straight_path_collision=across.hits[0]["contacts"][0]["pair"],new_snapshot_tracks_free_cube=True),
                spatial_fixture=dict(axes=route.ik.names,rank=route.ik.rank,
                  target_world_mm=(inclined*1000).tolist(),residual_mm=route.ik.residual*1000,
                  limited_height_residual_mm=outer.ik.residual*1000,locking_Z_prevents_lift=True),
                cancelled_IK=True)


if __name__=="__main__":
    with TemporaryDirectory() as temp:
        report=solve(Path(temp))
    data=json.dumps(report,ensure_ascii=False,indent=2)
    (ROOT/"evidence/tool-position.json").write_text(data+"\n",encoding="utf8")
    print(data)
