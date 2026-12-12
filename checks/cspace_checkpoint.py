"""Export a changed simulation snapshot with no renderer; compare the moved body's occupied cells."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
os.environ.setdefault("MUJOCO_GL","disable")
import mujoco as mj
from studio.checkpoint import save
from studio.headless import open_project
from studio.project import Project
from studio.scene import make_object


def test(folder):
    proj=Project.open(ROOT/"examples/V2_J1_J2").save_as(folder/"裸臂")
    post=make_object("movable","block")
    post.update(pos=[1.,.7,.11],size=[.03,.03,.22])
    proj.data["scene"].append(post)
    proj.save()
    state=proj.root/"experiments"/"移过方块.armstate"
    with open_project(proj.root) as s:
        s.set_target("J1",.68)
        for _ in range(40):
            s.step()
        free=next(i for i,t in enumerate(s.engine.model.jnt_type) if t==mj.mjtJoint.mjJNT_FREE)
        addr=s.engine.model.jnt_qposadr[free]
        s.engine.data.qpos[addr:addr+3]=[.145,-.005,.11]
        mj.mj_forward(s.engine.model,s.engine.data)
        q=[s.joints()[n]["value"] for n in ("J1","J2")]
        clock=s.clock
        save(s,state)
    contents={p.relative_to(proj.root):sha256(p.read_bytes()).digest() for p in proj.root.rglob("*") if p.is_file()}
    env=dict(os.environ,PYTHONUTF8="1",PYTHONDONTWRITEBYTECODE="1",ARMSTUDIO_SETTINGS_DIR=str(folder/"配置"))
    python=Path(sys.executable).with_name("python.exe")
    def cli(extra,dest):
        args=[python,"-B","-X","utf8",ROOT/"main.py",proj.root,"--cspace","--samples","11","--grid","29","29",
              "--output",dest,*extra]
        r=subprocess.run(args,cwd=folder,env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=35)
        return r.returncode,r.stderr.decode("utf8","replace")
    initial=folder/"初始.json"
    moved=folder/"恢复的现场.json"
    assert cli([],initial)==(0,"")
    assert cli(["--from-checkpoint",state.relative_to(proj.root)],moved)==(0,"")
    a=json.loads(initial.read_bytes())
    b=json.loads(moved.read_bytes())
    assert a["snapshot_time_s"]==0 and b["snapshot_time_s"]==clock and b["start"]==q
    assert a["line"]["samples"][0]["q"]!=q and b["line"]["samples"][0]["q"]==q
    za,zb=a["grid"]["values"],b["grid"]["values"]
    delta=sum(x!=y for ra,rb in zip(za,zb) for x,y in zip(ra,rb))
    assert delta>30
    assert contents=={p.relative_to(proj.root):sha256(p.read_bytes()).digest() for p in proj.root.rglob("*") if p.is_file()}
    # A file from a different compiled model must never be silently applied.
    proj.data["base"]["pos"][0]+=.1
    proj.save()
    missing=folder/"不兼容.json"
    rc,msg=cli(["--from-checkpoint",state],missing)
    assert rc and not missing.exists() and "不一致" in msg,(rc,msg)
    return dict(preserved_checkpoint=True,file_paths_relative_to_project=True,simulated_time=clock,
                axes_after_restoring=q,different_grid_cells=delta,grid_size=29*29,
                original_project_unchanged=True,incompatible_refused=True)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--report",type=Path)
    args=parser.parse_args()
    with TemporaryDirectory(prefix="构型现场 ") as folder:
        raw=json.dumps(test(Path(folder)),indent=2)
        if args.report:
            args.report.write_text(raw+"\n","utf8")
        print(raw)
