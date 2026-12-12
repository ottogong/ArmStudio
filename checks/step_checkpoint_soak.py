"""两个真实计算进程并排推进 V2，反复在运动和接触期间保存、退出、重新打开。"""
import argparse
from hashlib import file_digest
import json
from math import cos,dist,radians,sin
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.example_workspace import copy_template
from studio.scene import make_object
from studio.step_client import StepClient


def digest(path):
    with path.open("rb") as f:return file_digest(f,"sha256").hexdigest()


def check(install,cycles,tmp):
    project=copy_template(ROOT/"examples/V2_J1_J2",tmp/"裸臂 有挡块")
    post=make_object("arc_post","obstacle")
    post.update(pos=[.30*cos(radians(10)),-.15+.30*sin(radians(10))+.244,.12],size=[.008,.008,.080])
    project.data["scene"].append(post)
    project.save()
    def tree():
        return {p.relative_to(project.root).as_posix():digest(p) for p in project.root.rglob("*") if p.is_file()}
    original=tree()
    options=dict(runtime=install,timeout=45.)
    if Path(install).is_file():options["app_dir"]=ROOT
    errors=dict(q_rad=0.,dq_rad_s=0.,target_rad=0.,tip_world_m=0.,time_s=0.)
    files=[]
    global_steps=checked=contact_checks=0
    moving=touching=0
    contact_pairs=set()
    clock=monotonic()
    def compare(l,r):
        nonlocal checked,contact_checks
        checked+=1
        for k in ("q_rad","dq_rad_s","target_rad"):
            err=max(abs(l[k][n]-r[k][n]) for n in l[k])
            errors[k]=max(errors[k],err)
        errors["tip_world_m"]=max(errors["tip_world_m"],dist(l["tip_world_m"],r["tip_world_m"]))
        errors["time_s"]=max(errors["time_s"],abs(l["time_s"]-r["time_s"]))
        assert l["contacts"]==r["contacts"],(checked,global_steps,l["contacts"],r["contacts"])
        if l["contacts"]:
            contact_checks+=1
            if isinstance(l["contacts"],list):
                contact_pairs.update(" / ".join((c["a"],c["b"])) for c in l["contacts"] if isinstance(c,dict))
        assert max(errors.values())<1e-9,(checked,global_steps,errors)
    # Skip replay of an action after any transport interruption. Each segment owns a new checkpoint name.
    last=None
    with StepClient(project.root,**options) as uninterrupted:
        for cycle in range(cycles):
            out=tmp/f"接回 {cycle:03}.armstate"
            with StepClient(project.root,from_checkpoint=last,checkpoint_out=out,**options) as segmented:
                initial=segmented.observe()
                assert initial["step_index"]==0
                compare(uninterrupted.observe(),initial)
                frozen=segmented.probe({"J1":radians(10),"J2":radians(80)},differential=True)
                assert frozen["blocked"] and frozen["differential"]["rank"]==2
                assert segmented.observe()==initial
                local=0
                # Long holds stress learned transmission state. Short commands leave velocity at restarts.
                for count,a,b in [(2639,-35,80),(317,55,80),(2031,10,80),(41,9,80),(2889,10,80),
                                  (113,30,95),(1711,-25,112),(29,15,84),(401,10,80)]:
                    target={"J1":radians(a),"J2":radians(b)}
                    left=uninterrupted.step(count,target)
                    right=segmented.step(count,target)
                    global_steps+=count;local+=count
                    assert left["step_index"]==global_steps and right["step_index"]==local
                    compare(left,right)
                # Vary the on-disk boundary between moving free-space and a loaded contact solution.
                steps,final_target=(17,{"J1":radians(-30),"J2":radians(112)}) if cycle%2 else (2000,{"J1":radians(10),"J2":radians(80)})
                l=uninterrupted.step(steps,final_target)
                r=segmented.step(steps,final_target)
                global_steps+=steps
                compare(l,r)
                end=segmented.observe()
                moving+=int(max(map(abs,end["dq_rad_s"].values()))>.005)
                touching+=int(bool(end["contacts"]))
            assert out.is_file()
            files.append((out,digest(out)))
            last=out
        with StepClient(project.root,from_checkpoint=last,**options) as final:
            compare(uninterrupted.observe(),final.observe())
        result=uninterrupted.observe()
    assert tree()==original and all(digest(p)==h for p,h in files)
    assert moving>0 and touching>0 and contact_checks>0
    data=dict(project_files_unchanged=len(original),cycles=cycles,saved_checkpoints=len(files),
              emitted_checkpoints_unchanged=True,physics_steps_per_simulation=global_steps,
              simulation_seconds=result["time_s"],compared_feedback_packets=checked,matching_contact_packets=contact_checks,
              checkpoints_with_motion=moving,checkpoints_touching=touching,contact_pairs=sorted(contact_pairs)[:4],
              maximum_error=errors,elapsed_wall_s=round(monotonic()-clock,3),hardware=False)
    manifest=Path(install)/"portable-manifest.json"
    if manifest.is_file():data["application_commit"]=json.loads(manifest.read_bytes())["application_git_commit"]
    return data


if __name__=="__main__":
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("install",type=Path)
    ap.add_argument("--cycles",type=int,default=36)
    ap.add_argument("--report",type=Path)
    a=ap.parse_args()
    if a.cycles<2:ap.error("至少两次恢复，分别在两类边界验证")
    with TemporaryDirectory(prefix="ArmStudio-step-resume-") as d:
        r=check(a.install.resolve(),a.cycles,Path(d))
    txt=json.dumps(r,ensure_ascii=False,indent=2)+"\n"
    if a.report:a.report.write_text(txt,encoding="utf8")
    print(txt)
