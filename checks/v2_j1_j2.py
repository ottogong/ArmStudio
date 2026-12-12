"""验收 V2 双轴裸臂的装配尺寸、独立关节运动和默认 Python 示例。"""
import argparse
import json
from math import cos, degrees, radians, sin
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

import mujoco as mj
import numpy as np

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
from studio.control import Session
from studio.example_workspace import copy_template


AXES = ("J1", "J2")
HOME_DEG = (30., 95.)
SHOULDER_XY = np.array([0., -.150])


def drawing(q):
    """CAD 装配表的独立参考，单位米。250 mm 是裸型材端面，腕轴位置为另一基准。"""
    a, b = q
    elbow = SHOULDER_XY + .300*np.array([cos(a), sin(a)])
    tip = elbow + .250*np.array([cos(a+b), sin(a+b)])
    return elbow, np.array([*tip, .120])


def check_model(session):
    model, data = session.engine.model, session.engine.data
    ctrl = session.joints()
    assert set(ctrl) == set(AXES) and model.nu == 2, (ctrl, model.nu)
    ids = [model.joint(name).id for name in AXES]
    robot_body = int(model.jnt_bodyid[ids[0]])
    root_body = robot_body
    while model.body_parentid[root_body]:
        root_body = int(model.body_parentid[root_body])
    robot_joints = [i for i in range(model.njnt) if model.body_rootid[model.jnt_bodyid[i]] == root_body]
    assert set(robot_joints) == set(ids), robot_joints
    assert set(np.flatnonzero(model.jnt_type != mj.mjtJoint.mjJNT_FREE)) == set(ids)
    assert all(model.jnt_type[i] == mj.mjtJoint.mjJNT_HINGE for i in ids)
    assert set(model.actuator_trnid[:, 0]) == set(ids)
    np.testing.assert_allclose(data.xaxis[ids], [[0,0,1], [0,0,1]], atol=1e-7)
    np.testing.assert_allclose(data.xanchor[ids[0],:2], SHOULDER_XY, atol=1e-6)
    np.testing.assert_allclose([degrees(ctrl[n]["value"]) for n in AXES], HOME_DEG, atol=.005)
    # A fixed pair of fingers can survive removal of every jaw actuator. Inspect the
    # actual shapes carried by the distal link, down through any fixed child bodies.
    distal = int(model.jnt_bodyid[ids[1]])
    moving = {distal}
    for i in range(distal+1, model.nbody):
        if model.body_parentid[i] in moving:
            moving.add(i)
    vertices = []
    for g in range(model.ngeom):
        if model.geom_bodyid[g] not in moving or model.geom_type[g] != mj.mjtGeom.mjGEOM_MESH:
            continue
        mesh = model.geom_dataid[g]
        start = model.mesh_vertadr[mesh]
        local = model.mesh_vert[start:start+model.mesh_vertnum[mesh]]
        vertices.append(local @ data.geom_xmat[g].reshape(3,3).T + data.geom_xpos[g])
    assert vertices, "J2 及其子连杆没有 CAD 外观网格"
    cloud = np.vstack(vertices)
    a, b = np.radians(HOME_DEG)
    axis = np.array([cos(a+b), sin(a+b)])
    normal = np.array([-axis[1], axis[0]])
    elbow, tip = drawing((a,b))
    distance = (cloud[:,:2]-elbow) @ axis
    end = cloud[distance >= .2498]
    np.testing.assert_allclose(distance.max(), .250, atol=.0002, err_msg="小臂网格超出裸型材端面或缺少末段")
    assert end.size > 0
    lateral = (end[:,:2]-tip[:2]) @ normal
    bounds = np.array([lateral.min(), lateral.max(), end[:,2].min(), end[:,2].max()])
    np.testing.assert_allclose(bounds, [-.010,.010,.110,.130], atol=.0002, err_msg="端面截面不是 20×20 mm 型材")
    device_words = ("jaw","finger","gripper","wrist","手指","夹爪","腕部")
    names = [model.body(i).name for i in range(model.nbody)]
    names += [model.geom(i).name for i in range(model.ngeom)]
    names += [model.mesh(i).name for i in range(model.nmesh)]
    assert not any(word in name.casefold() for name in names for word in device_words), names
    return dict(joints=list(AXES),actuators=[model.actuator(i).name for i in range(model.nu)],
                distal_mesh_extent_mm=round(distance.max()*1000,5),
                section_width_height_mm=[round((bounds[1]-bounds[0])*1000,5),round((bounds[3]-bounds[2])*1000,5)])


def drive_one(session, axis, angle):
    session.reset()
    initial = session.joints()
    start_tip = np.array(session.pose()["pos"])
    j2 = session.engine.model.joint("J2").id
    start_elbow = session.engine.data.xanchor[j2,:2].copy()
    session.trajectory([(1.2, {axis:radians(angle)})])
    session.wait(1.)
    joints = session.joints()
    q = np.array([joints[n]["value"] for n in AXES])
    elbow, tip = drawing(q)
    raw_tip = np.array(session.pose()["pos"])
    raw_elbow = session.engine.data.xanchor[j2,:2].copy()
    error_mm = max(np.linalg.norm(raw_tip-tip),np.linalg.norm(raw_elbow-elbow))*1000
    assert error_mm < .1, (axis, error_mm, tip, raw_tip)
    other = "J2" if axis == "J1" else "J1"
    assert abs(degrees(joints[axis]["value"])-angle)<1., (axis,joints)
    assert abs(degrees(joints[other]["value"]-initial[other]["value"]))<1., (other,joints)
    tip_travel = np.linalg.norm(raw_tip-start_tip)*1000
    elbow_travel = np.linalg.norm(raw_elbow-start_elbow)*1000
    assert tip_travel>45 and (elbow_travel>60 if axis=="J1" else elbow_travel<4), (axis,tip_travel,elbow_travel)
    return dict(target_deg=angle,actual_deg=np.degrees(q).tolist(),tip_travel_mm=tip_travel,
                elbow_travel_mm=elbow_travel,tip_world_mm=(raw_tip*1000).tolist(),drawing_error_mm=error_mm)


def example(project):
    script=project.data["scripts"][0]
    proc=subprocess.run([sys.executable,"-B","-X","utf8",str(APP/"main.py"),str(project.root/"project.json"),
                         "--script",script,"--record"], cwd=project.root, capture_output=True,
                        encoding="utf8",timeout=90)
    assert proc.returncode==0, proc.stdout+"\n"+proc.stderr
    path=Path(next(s.partition("=")[2] for s in proc.stdout.splitlines() if s.startswith("RUN_RECORD=")))
    events=[json.loads(line) for line in path.read_bytes().splitlines()]
    assert events[0]["script_clock"]=="command" and events[-1].get("result")=="脚本完成"
    samples=[s for s in events if s["event"]=="sample"]
    assert samples and all(not s.get("error") for s in samples)
    q=np.array([[s["joints"][n]["value"] for n in AXES] for s in samples])
    tips=np.array([s["tip"]["pos"] for s in samples])
    errors=[np.linalg.norm(drawing(angles)[1]-pos)*1000 for angles,pos in zip(q,tips)]
    travel=np.linalg.norm(tips-tips[0],axis=1)*1000
    assert max(errors)<.1 and max(travel)>50, (max(errors),max(travel))
    assert all(np.degrees(np.ptp(q,axis=0))>10), np.degrees(np.ptp(q,axis=0))
    np.testing.assert_allclose(np.degrees(q[-1]), HOME_DEG, atol=1.)
    return dict(script=script,samples=len(q),sim_s=events[-1]["t"],peak_tip_travel_mm=float(max(travel)),
                joint_span_deg=np.degrees(np.ptp(q,axis=0)).tolist(),final_deg=np.degrees(q[-1]).tolist(),
                max_drawing_error_mm=max(errors),stdout=[e["text"] for e in events if e["event"]=="output"])


def run(source):
    with TemporaryDirectory(prefix="V2 双轴验收 ") as temp:
        project=copy_template(source,Path(temp)/"新工程")
        with Session(project) as session:
            model=check_model(session)
            probes={axis:drive_one(session,axis,angle) for axis,angle in (("J1",48.),("J2",72.))}
        return dict(project=project.data["name"],model=model,independent_moves=probes,example=example(project))


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project",type=Path,nargs="?",default=APP/"examples/V2_J1_J2")
    parser.add_argument("--report",type=Path,help="选填，写入可保留的数值结果")
    args=parser.parse_args()
    result=json.dumps(run(args.project),ensure_ascii=False,indent=2)
    if args.report:
        args.report.parent.mkdir(parents=True,exist_ok=True)
        args.report.write_text(result+"\n",encoding="utf8")
    print(result)
