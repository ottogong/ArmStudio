"""同一 JSONL 进程中试算构型、继续运动，逐字节核对完整现场。"""
import argparse
import json
from math import cos, dist, pi, sin
from pathlib import Path
import shutil
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch
import xml.etree.ElementTree as ET

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))


def session(project,commands,*opts):
    data="".join(json.dumps(q,ensure_ascii=False)+"\n" for q in commands).encode("utf8")
    p=subprocess.run([sys.executable,"-B","-X","utf8","-m","studio.headless_stream",project,*opts],
                     cwd=ROOT,input=data,capture_output=True,timeout=40)
    assert p.returncode==0,p.stderr.decode("utf8","replace")
    replies=list(map(json.loads,p.stdout.splitlines()))
    assert len(replies)==len(commands)
    return replies


def performance(project):
    from studio.headless import open_project,freeze
    from studio.headless_stream import StepServer
    with open_project(project) as arm:
        plain=[]
        for _ in range(5):
            t=perf_counter()
            space=freeze(arm)
            space.point(space.start)
            space.local_mapping()
            plain.append((perf_counter()-t)*1e3)
        server=StepServer(arm)
        operation=dict(op="probe",differential=True)
        with patch("studio.headless.freeze",wraps=freeze) as copies:
            t=perf_counter()
            server.dispatch(operation)
            first=(perf_counter()-t)*1e3
            latencies=[]
            for _ in range(120):
                server.dispatch(dict(op="step",count=1))
                t=perf_counter()
                server.dispatch(operation)
                latencies.append((perf_counter()-t)*1e3)
            assert copies.call_count==1
        return dict(refreeze_point_and_mapping_median_ms=round(median(plain),4),first_probe_ms=round(first,4),
                    probes_interleaved_with_steps=120,freeze_count=1,median_ms=round(median(latencies),4),
                    p95_ms=round(sorted(latencies)[113],4))


def moving_scene_performance(project):
    from studio.headless import freeze, open_project
    from studio.headless_stream import StepServer
    with open_project(project) as arm, patch("studio.headless.freeze",wraps=freeze) as copies:
        server=StepServer(arm)
        after_step=[]
        same_step=[]
        for _ in range(20):
            server.dispatch(dict(op="step",count=1))
            for timings in (after_step,same_step):
                started=perf_counter()
                server.dispatch(dict(op="probe",differential=True))
                timings.append((perf_counter()-started)*1000)
        assert copies.call_count==len(after_step)
        return dict(physical_steps=len(after_step),probes=2*len(after_step),freeze_count=copies.call_count,
                    after_step_median_ms=round(median(after_step),4),same_step_median_ms=round(median(same_step),4))


def feedback_outside_limit(project):
    limits=session(project,[dict(op="describe")])[0]["result"]["limits_rad"]
    targets={n:bounds[1] for n,bounds in limits.items()}
    requests=[dict(op="step",target_rad=targets,count=1401),dict(op="probe"),dict(op="observe"),
              dict(op="probe",q_rad=targets),dict(op="observe")]
    initial,rejected,actual,candidate,after=session(project,requests)
    assert actual==initial==after
    result=actual["result"]
    excess=result["q_rad"]["J1"]-targets["J1"]
    assert excess>0 and rejected["error"]["code"]=="invalid_request"
    assert "当前反馈 J1" in rejected["error"]["message"] and "observe" in rejected["error"]["message"]
    assert candidate["ok"] and candidate["result"]["q_rad"]==targets
    difference=dist(candidate["result"]["tip_world_m"],result["tip_world_m"])
    assert difference>1e-6
    return dict(step=1401,j1_limit_rad=targets["J1"],j1_feedback_rad=result["q_rad"]["J1"],
                j1_excess_rad=excess,default_error=rejected["error"]["message"],
                actual_vs_requested_tip_distance_m=difference,observe_unchanged=actual==after)


def check(folder):
    from studio.headless import open_project,advance_steps,save_checkpoint
    v2=ROOT/"examples/V2_J1_J2"
    start=folder/"进行中的轨迹.armstate"
    with open_project(v2) as arm:
        arm.schedule([(.45,{"J1":.72,"J2":1.45}),(.7,{"J1":.65,"J2":1.56})])
        advance_steps(arm,20)
        assert arm.trajectory_active
        save_checkpoint(arm,start)
    q1,q2=.67,1.48
    steps=[dict(op="observe"),dict(id=1,op="step",count=40),dict(id=2,op="step",count=37)]
    probes=[dict(op="probe",differential=True),dict(op="probe",q_rad={"J2":q2,"J1":q1},differential=True),
            dict(op="probe",q_rad={"J1":9,"J2":1.5}),dict(op="probe",q_rad={"J1":.6}),
            dict(op="probe",q_rad={"x":q1,"J1":q2}),dict(op="probe",q_rad=None),
            dict(op="probe",q_rad={"J1":True,"J2":q2}),dict(op="probe",differential=1)]
    commands=[steps[0],*probes,steps[1],dict(op="probe",differential=True),steps[2],dict(op="close")]
    trace=folder/"试算后.armstate"
    reference=folder/"直接走步.armstate"
    replies=session(v2,commands,"--from-checkpoint",start,"--checkpoint-out",trace)
    plain=session(v2,[*steps,dict(op="close")],"--from-checkpoint",start,"--checkpoint-out",reference)
    assert [r["ok"] for r in replies]==[True,True,True,*([False]*6),True,True,True,True]
    for row in replies[3:9]:
        assert row["error"]["code"]=="invalid_request"
    initial=replies[0]["result"]
    same=replies[1]["result"]
    original=replies[2]["result"]
    assert same["q_rad"]==initial["q_rad"] and same["time_s"]==initial["time_s"]
    assert dist(same["tip_world_m"],initial["tip_world_m"])<1e-12
    assert replies[9]==plain[1] and replies[11]==plain[2]
    moved=replies[10]["result"]
    assert moved["step_index"]==40 and moved["q_rad"]==plain[1]["result"]["q_rad"]
    assert dist(moved["tip_world_m"],plain[1]["result"]["tip_world_m"])<1e-12
    assert trace.read_bytes()==reference.read_bytes()
    payload=json.loads(trace.read_bytes())["payload"]
    assert payload["motion"] and any(abs(x)>1e-4 for x in plain[2]["result"]["dq_rad_s"].values())
    expected=[.30*cos(q1)+.25*cos(q1+q2),-.15+.30*sin(q1)+.25*sin(q1+q2),.12]
    scale=pi/180*1000
    tangents={"J1":[scale*(-.30*sin(q1)-.25*sin(q1+q2)),scale*(.30*cos(q1)+.25*cos(q1+q2)),0],
              "J2":[-scale*.25*sin(q1+q2),scale*.25*cos(q1+q2),0]}
    assert dist(expected,original["tip_world_m"])<1e-9
    d=original["differential"]
    max_error=max(dist(tangents[n],d["tangent_mm_per_deg"][n]) for n in tangents)
    assert d["rank"]==2 and max_error<1e-8

    bench=ROOT/"examples/bench"
    pose=dict(op="probe",q_rad={"shoulder":.1,"elbow":.3})
    replies=session(bench,[dict(op="probe",differential=True),pose,
                  dict(op="step",count=42,target_rad={"shoulder":.25,"elbow":.5}),pose,dict(op="reset"),pose])
    straight,before,_,after,_,reset=[r["result"] for r in replies]
    assert straight["differential"]["rank"]==1 and straight["differential"]["condition"] is None
    hit=before["contacts"][0]
    assert before["blocked"] and hit["pair"]==["cube","paddle"] and hit["distance_m"]<0
    assert after["step_index"]==42 and not after["blocked"] and not after["contacts"]
    assert reset==before and before["differential"] is None
    spatial=folder/"非平行轴"
    shutil.copytree(bench,spatial,ignore=shutil.ignore_patterns("runs","__pycache__"))
    robot=spatial/json.loads((spatial/"project.json").read_bytes())["robot"]
    tree=ET.parse(robot)
    tree.find(".//joint[@name='elbow']").set("axis","1 0 0")
    tree.write(robot,encoding="utf-8")
    first,error,recovered,stepped=session(spatial,[pose,dict(pose,differential=True),pose,dict(op="step",count=1)])
    assert first==recovered and first["ok"] and stepped["result"]["step_index"]==1
    assert error["error"]["code"]=="invalid_request" and "不平行" in error["error"]["message"]
    return dict(original_model="V2 双轴裸臂",current_probe_q_rad=moved["q_rad"],
                requested_tip_world_m=original["tip_world_m"],analytic_tangent_error_mm_per_deg=max_error,
                rank_bent=d["rank"],rank_extended=1,full_checkpoint_byte_equal=True,
                original_queue_active_after_77_steps=True,recoverable_invalid_requests=6,
                moving_cube_contact_before=hit["distance_m"],moving_cube_blocked_after_42_steps=after["blocked"],
                nonplanar_error=error["error"]["message"],v2_local_latency=performance(v2),
                moving_scene_local_latency=moving_scene_performance(bench),soft_limit=feedback_outside_limit(v2))


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report",type=Path)
    args=parser.parse_args()
    with TemporaryDirectory(prefix="同进程单点试算 ") as td:
        data=check(Path(td))
    output=json.dumps(data,ensure_ascii=False,indent=2)+"\n"
    if args.report:
        args.report.write_text(output,"utf8")
    print(output,end="")
