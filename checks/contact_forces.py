"""通过静力平衡、滑动功率、真实夹持及原始采样验证 MuJoCo 接触反馈。"""
import argparse
from bisect import bisect_right
import csv
import hashlib
import json
from functools import reduce
from math import dist, inf, isclose, nextafter
from operator import add
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

import mujoco as mj
import numpy as np

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import r2_grip_transfer
from studio.contact_analysis import analyze, export_csv, read_log
from studio.control import Session
from studio.motion_replay import MotionReplay
from studio.project import Project
from studio.workbench_runs import Segment

DEMO=ROOT/"assets/motion/r2-grip/contact-transfer.jsonl"


class ArchiveClock(Session):
    """5ce0bbb 的脚本由累计仿真秒驱动。仅为这个已发行的旧记录还原当时的目标输入。"""

    def _apply_motion(self):
        if self._motion is None:
            return
        start,times,poses,keys=self._motion
        elapsed=min(self.clock+self.dt-start,times[-1])
        i=min(bisect_right(times,elapsed),len(times)-1)
        t=(elapsed-times[i-1])/(times[i]-times[i-1])
        blend=t*t*(3-2*t)
        for key in keys:
            first,last=poses[i-1][key],poses[i][key]
            self.engine.set_target(key,first+blend*(last-first) if t<1 else last)
        if elapsed>=times[-1]:
            self._motion=None


def sample_stream(path):
    rows=[json.loads(line) for line in path.read_bytes().splitlines()]
    assert rows[0]["event"]=="start" and rows[-1].get("result")=="脚本完成", path
    return rows[0], [r for r in rows if r["event"]=="sample"], [
        (r["t"],r["text"]) for r in rows if r["event"]=="output"]


def compare_archive(archived,reproduced,current):
    old,old_rows,old_phases=sample_stream(archived)
    legacy,legacy_rows,legacy_phases=sample_stream(reproduced)
    new,new_rows,new_phases=sample_stream(current)
    assert old["script"]==legacy["script"]==new["script"]=="04_grip_transfer.py"
    assert old["motion"]==legacy["motion"]==new["motion"]
    assert old_phases==legacy_phases==new_phases
    assert [r["t"] for r in old_rows]==[r["t"] for r in legacy_rows]==[r["t"] for r in new_rows]
    first_target=first_feedback=first_contact=None
    for i,(record,legacy_row,new_row) in enumerate(zip(old_rows,legacy_rows,new_rows,strict=True)):
        t=record["t"]
        for key in ("qpos","objects","tip","contacts"):
            assert record[key]==legacy_row[key], (i,t,key,"历史输入下的原始物理量有差异")
        for name,joint in record["joints"].items():
            for key in ("value","target"):
                archived_value=joint[key]
                assert archived_value==legacy_row["joints"][name][key], (i,t,name,key)
                live=new_row["joints"][name][key]
                if live!=archived_value:
                    change=dict(sample_index=i,time_s=t,joint=name,archived=archived_value,current=live)
                    if key=="target" and first_target is None:
                        first_target=change
                    if key=="value" and first_feedback is None:
                        first_feedback=change
        if record["contacts"]!=new_row["contacts"] and first_contact is None:
            first_contact=dict(sample_index=i,time_s=t,points=len(record["contacts"]))
    return dict(script=old["script"], model_sha256=old["motion"]["sha256"], mujoco=old["motion"]["mujoco"],
                source_format="ScriptRunner JSONL · motion/v1",
                archived_target_clock="5ce0bbb · 累计仿真秒", current_target_clock="42b3bfd · 相对物理步",
                script_sha256_lf=hashlib.sha256((ROOT/"examples/Arm500_R2/scripts"/old["script"])
                                                .read_text(encoding="utf8").encode()).hexdigest(),
                phases_s=[list(p) for p in old_phases], raw_samples=len(old_rows),
                equal_times_and_phases=True, archived_clock_exact_qpos_tip_objects_contacts_joints=True,
                first_new_clock_target_difference=first_target,first_new_clock_feedback_difference=first_feedback,
                first_new_clock_raw_contact_difference=first_contact)


def verify_live(report,observer,dt,log):
    # 台面接触或夹爪尚未接触时也核对。将 JSONL 秒数定位到直接读取 mj_contactForce 的同一物理步。
    native={round(s["t"]/dt):s for phase in observer.samples.values() for s in phase}
    _,frames,_=sample_stream(log)
    raw={r["t"]:r for r in frames}
    origin=native[round(report.points[0]["t"]/dt)]["xyz"]
    for p in report.points:
        step=native[round(p["t"]/dt)]
        assert abs(step["t"]-p["t"])<1e-8
        for i,finger in enumerate(("left_pad","right_pad")):
            forces=[c["normal_force_n"] for c in raw[p["t"]]["contacts"]
                    if {c["a"],c["b"]}=={"cube",finger} and c["constraint_active"] and c["normal_force_n"]>0]
            # 原生观察器依次 += 各接触点，Python 3.12 的内置 sum 使用补偿求和。
            assert reduce(add,forces,0.)==step["force"][i], (p["t"],finger,"MuJoCo 法向力")
            assert sum(forces,0.)==p["sides"][i]["normal_n"], (p["t"],finger,"分析汇总")
        assert p["bilateral"]==all(f>0 for f in step["force"][:2]), (p["t"],"双侧受力")
        assert p["displacement_mm"]==1000*dist(origin,step["xyz"]), (p["t"],"方块位移")


def statics():
    project=Project.open(ROOT/"examples/bench")
    with Session(project) as arm:
        arm.wait(.5)
        e=arm.engine
        m,d=e.model,e.data
        body=e._objects["cube"]
        mass=float(m.body_mass[body])
        weight=-mass*m.opt.gravity
        rows=[c for c in arm.contacts() if {c["a"],c["b"]}=={"table","cube"}]
        def on_cube(c):
            return (1 if c["b"]=="cube" else -1)*np.asarray(c["force_world_on_b_n"])
        support=sum(on_cube(c) for c in rows)
        assert len(rows)==4 and all(c["constraint_active"] and c["normal_force_n"]>0 for c in rows)
        assert np.allclose(support,weight,atol=1e-6)
        assert max(c["slip_speed_m_s"] for c in rows)<1e-8
        # 赋予一次性验证实例明确的平移与自转，独立计算各接触表面点速度。
        j=m.body_jntadr[body]
        v=m.jnt_dofadr[j]
        for key in ("cube","table"):
            geom=m.geom(key).id
            m.geom_condim[geom]=6
            m.geom_friction[geom]=[.5,.1,.1]
        d.qvel[v:v+6]=[.15,0,0,0,0,1.2]
        mj.mj_forward(m,d)
        rows=[c for c in arm.contacts() if {c["a"],c["b"]}=={"table","cube"}]
        power=0
        wrench_force=np.zeros(3)
        wrench_moment=np.zeros(3)
        direct_torque=np.zeros(3)
        errors=[]
        omega=d.xmat[body].reshape(3,3)@d.qvel[v+3:v+6]
        for c in rows:
            normal=np.asarray(c["normal_a_to_b"])
            force=on_cube(c)
            couple=np.asarray(c["torque_world_on_b_nm"])*(1 if c["b"]=="cube" else -1)
            direct_torque+=couple
            wrench_force+=force
            wrench_moment+=np.cross(c["point_world_m"]-d.xpos[body],force)+couple
            vel=d.qvel[v:v+3]+np.cross(omega,c["point_world_m"]-d.xpos[body])
            tangent=vel-normal*np.dot(vel,normal)
            errors.append(abs(np.linalg.norm(tangent)-c["slip_speed_m_s"]))
            power+=force@tangent
            assert isclose(np.linalg.norm(force-normal*(force@normal)),c["tangent_force_n"],abs_tol=1e-12)
        assert max(errors)<1e-10 and power<0
        assert np.linalg.norm(direct_torque)>1e-5
        assert np.allclose(wrench_force,d.qfrc_constraint[v:v+3],atol=1e-9)
        assert np.allclose(wrench_moment,d.xmat[body].reshape(3,3)@d.qfrc_constraint[v+3:v+6],atol=1e-9)
        # 几何体分开时接触对消失。
        d.qpos[m.jnt_qposadr[j]+2]+=.2
        mj.mj_forward(m,d)
        assert arm.contacts()==[]
        return dict(mass_kg=mass,expected_support_n=weight.tolist(),measured_support_n=support.tolist(),
                    points=4,tangent_dissipated_power_w=power,max_slip_speed_error_m_s=max(errors),
                    signed_spinning_contact_couple_nm=direct_torque.tolist(),generalized_wrench_verified=True,
                    no_cube_contact_when_separated=True)


def compatibility():
    def row(t,rows,y=0):
        return dict(time=t,contact_rows=rows,objects={"cube":[0,y,0]})
    def contact(a,b,fn,force,slip):
        return dict(a=a,b=b,normal_force_n=fn,force_world_on_b_n=force,slip_speed_m_s=slip,
                    tangent_force_n=0,constraint_active=True)
    # A/B 的 geom 顺序相反，一侧有两个接触点。
    points=[contact("cube","left",2,[-2,0,0],.008),contact("left","cube",1,[1,0,0],.002),
            contact("cube","right",4,[4,0,0],.004)]
    s=Segment(samples=[row(0,[]),row(.1,points),row(.2,points,.01),row(.3,[]),
                       row(.4,[dict(a="cube",b="left",distance=-.01)]),row(.5,None),
                       row(.6,[dict(a="left",b="cube",constraint_active=False)]),row(.7,points),row(2,points)])
    r=analyze(s,"cube",["left"],["right"])
    first=r.points[1]["sides"][0]
    assert first["force_on_target_n"]==[3,0,0] and first["loaded_points"]==first["points"]==2
    assert first["normal_n"]==3 and isclose(first["slip_speed_mm_s"],6)
    assert r.points[2]["displacement_mm"]==10 and isclose(r.points[2]["sides"][0]["slip_path_mm"],.6)
    assert r.points[3]["sides"][0]["slip_path_mm"] is None
    assert r.points[4]["sides"][0]["points"]==1 and r.points[4]["sides"][0]["normal_n"] is None
    assert r.points[5]["sides"][0]["points"] is None
    assert r.points[6]["sides"][0]["points"]==1 and r.points[6]["sides"][0]["normal_n"]==0
    assert r.points[8]["sides"][0]["slip_path_mm"]==0
    old=analyze(read_log(DEMO.with_name("transfer.jsonl"))[-1],"cube",["left_pad"],["right_pad"])
    assert any(p["sides"][0]["points"] and p["sides"][0]["normal_n"] is None for p in old.points)
    return dict(old_existing_log_no_invented_force=True,inactive_and_empty_distinguished=True,
                signs_and_multi_point_groups=True,known_relative_distance_mm=.6,gap_resets_integral=True)


def gripper(temp,publish):
    project=Project.open(ROOT/"examples/Arm500_R2").save_as(temp/"R2")
    direct,log=r2_grip_transfer.run(project)
    r=analyze(read_log(log)[-1],"cube",["left_pad"],["right_pad"])
    verify_live(r,direct,project.data["timestep"],log)
    carry=direct.samples["水平夹运"]
    lo,hi=carry[0]["t"],carry[-1]["t"]
    raw=[p for p in r.points if lo-1e-9<=p["t"]<=hi+1e-9]
    assert len(raw)>20 and all(p["bilateral"] for p in raw)
    force=[]
    for p in raw:
        step=min(carry,key=lambda m:abs(m["t"]-p["t"]))
        assert abs(step["t"]-p["t"])<1e-8
        values=[side["normal_n"] for side in p["sides"]]
        assert np.allclose(values,step["force"][:2],atol=1e-10)
        force.append(values)
    end=r.points[-1]
    assert not end["bilateral"] and [s["points"] for s in end["sides"]]==[0,0]
    assert 49<end["displacement_mm"]<51
    metadata=json.loads(log.read_text(encoding="utf8").splitlines()[0])["motion"]
    model=DEMO.parent/metadata["archive"]
    assert model.exists() and hashlib.sha256(model.read_bytes()).hexdigest()==metadata["sha256"]
    # 旧 JSONL 只保存采样时刻的目标，没有保存每个积分步的控制量。
    # 仅在对照试验中切换目标的插值时钟，物理引擎、脚本、记录器和分析器与当前运行共用。
    with patch.object(r2_grip_transfer,"Session",ArchiveClock):
        _,legacy_log=r2_grip_transfer.run(project)
    if publish:
        with DEMO.open("xb") as dest,legacy_log.open("rb") as src:
            shutil.copyfileobj(src,dest)
    comparison=compare_archive(DEMO,legacy_log,log)
    # 负例只更改临时副本的一个接触点受力，一个可表示的浮点间距也应检出。
    tampered=temp/"single-force-change.jsonl"
    rows=[json.loads(line) for line in legacy_log.read_bytes().splitlines()]
    sample,point=next((row,c) for row in rows if row["event"]=="sample" for c in row["contacts"]
                      if {c["a"],c["b"]}=={"cube","left_pad"} and c["constraint_active"] and c["normal_force_n"]>0)
    point["normal_force_n"]=nextafter(point["normal_force_n"],inf)
    tampered.write_text("\n".join(json.dumps(row) for row in rows),encoding="utf8")
    try:
        compare_archive(DEMO,tampered,log)
    except AssertionError as exc:
        assert exc.args[0][1:3]==(sample["t"],"contacts"), exc
    else:
        raise AssertionError("相同历史输入的接触力改动未被检出")
    comparison["one_ulp_force_change_rejected_s"]=sample["t"]
    stored=analyze(read_log(DEMO)[-1],"cube",["left_pad"],["right_pad"])
    legacy=analyze(read_log(legacy_log)[-1],"cube",["left_pad"],["right_pad"])
    assert legacy.points==stored.points, "历史输入的接触力分析与随包记录不一致"
    first_difference=None
    for old,new in zip(stored.points,r.points,strict=True):
        assert (old["t"],old["bilateral"])==(new["t"],new["bilateral"])
        for a,b in zip(old["sides"],new["sides"],strict=True):
            assert (a["points"],a["loaded_points"])==(b["points"],b["loaded_points"]), old["t"]
        if old!=new and first_difference is None:
            first_difference=dict(time_s=old["t"], archive_normals_n=[s["normal_n"] for s in old["sides"]],
                                  current_normals_n=[s["normal_n"] for s in new["sides"]])
    comparison.update(archive_sha256=hashlib.sha256(DEMO.read_bytes()).hexdigest(),
                      archived_clock_exact_analysis_points=len(legacy.points),present_clock_native_samples=len(r.points),
                      equal_contact_counts_and_load_states=True,first_new_clock_analysis_difference=first_difference)
    replay=MotionReplay(DEMO)
    try:
        replay.seek(len(replay.segments)-1,raw[0]["t"],False)
        assert any("force_world_on_b_n" in c for c in replay.state()["contacts"])
    finally:
        replay.close()
    path=temp/"force.csv"
    export_csv(path,r,DEMO,1)
    with path.open(encoding="utf-8-sig",newline="") as f:
        records=list(csv.DictReader(f))
    assert len(records)==2*len(r.points) and records[-1]["normal_sum_N"]=="0.0"
    return dict(samples=len(r.points),raw_positive_samples=len(raw),raw_carry_sim_range_s=[raw[0]["t"],raw[-1]["t"]],
                per_step_count=len(carry),pressure_min_n=np.min(force,axis=0).tolist(),pressure_max_n=np.max(force,axis=0).tolist(),
                last_carry_estimated_slip_mm=[s["slip_path_mm"] for s in raw[-1]["sides"]],
                final_cube_center_net_displacement_mm=end["displacement_mm"],release_normal_n=[s["normal_n"] for s in end["sides"]],
                csv_rows=len(records),file_size=DEMO.stat().st_size,model_sha256=metadata["sha256"],
                archive_clock_comparison=comparison)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--publish",action="store_true")
    args=parser.parse_args()
    with TemporaryDirectory() as d:
        report=dict(mujoco=mj.__version__,static=statics(),compatibility=compatibility(),r2=gripper(Path(d),args.publish))
    text=json.dumps(report,indent=2,ensure_ascii=False)
    (ROOT/"evidence/contact-forces.json").write_text(text+"\n",encoding="utf8")
    print(text)
