"""从工程外的独立 Python 进程导入 API，用同工程 CLI 与普通 Session 作对照。"""
import argparse
from hashlib import file_digest
import json
from math import degrees, dist, radians
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(APP))
from studio.example_workspace import copy_template


CLIENT = '''import json
import sys
from pathlib import Path
from unittest.mock import patch

attempts=[]
class NoImages:
    def find_spec(self,name,*_):
        if name.split(".")[0] in ("cv2","PySide6","shiboken6","glfw","OpenGL"):
            attempts.append(name)
            raise RuntimeError("unexpected dependency "+name)
sys.meta_path.insert(0, NoImages())
from studio.headless import open_project, advance_steps, snapshot, freeze
assert "mujoco" not in sys.modules and "numpy" not in sys.modules
import mujoco as mj
from studio.control import Session

path=Path(sys.argv[1])
actual_close=Session.close
with (patch.object(Session,"close",autospec=True,side_effect=actual_close) as closed,
      patch.object(mj,"Renderer",side_effect=AssertionError("renderer allocation")) as renderer):
    with open_project(path) as arm:
        first=snapshot(arm)
        assert set(first)=={"time_s","joints_rad","tip_world_m"} and set(first["joints_rad"])=={"J1","J2"}
        assert not arm.engine.render_enabled and arm.status=="paused"
        advance_steps(arm,0)
        for invalid in (True, -1, 1., "4", None):
            try:
                advance_steps(arm,invalid)
            except ValueError:
                pass
            else:
                raise AssertionError(invalid)
        assert first==snapshot(arm)
        arm.set_target("J1",.4)
        advance_steps(arm,80)
        last=snapshot(arm)
        assert abs(last["time_s"]-80*arm.dt)<1e-12 and last["joints_rad"]["J1"]!=first["joints_rad"]["J1"]
        space=freeze(arm)
        assert space.start==tuple(last["joints_rad"][n] for n in space.names)
        start=list(space.start)
        end=[.7,1.5]
        trace=space.line(start,end,samples=17)
        before=space.point(end)
        arm.set_target("J1",.95)
        advance_steps(arm,40)
        assert last!=snapshot(arm) and before==space.point(end)
    try:
        with open_project(path/"project.json") as other:
            assert snapshot(other)==first
            raise KeyError("exit fixture")
    except KeyError:
        pass
    assert closed.call_count==2 and not renderer.called and not attempts
    assert before==space.point(end)
print(json.dumps(dict(first=first,last=last,start=start,end=end,trace=trace,closes=closed.call_count,
                      image_imports=attempts,renderer_calls=renderer.call_count,
                      lightweight_import=True,isolated=sys.flags.isolated)))
'''


def invoke(entry,args,folder):
    python=Path(sys.executable)
    if os.name=="nt" and python.name.lower()=="pythonw.exe":
        python=python.with_name("python.exe")
    p=subprocess.run([str(python),"-B","-X","utf8",str(entry),*map(str,args)],cwd=folder,
                     env=dict(os.environ,PYTHONPATH=str(APP),DISPLAY="",MUJOCO_GL="disable",PYTHONIOENCODING="utf8"),
                     encoding="utf8",capture_output=True,timeout=40,
                     creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
    assert p.returncode==0,(p.stderr,p.stdout)
    return json.loads(p.stdout)


def run(folder):
    from studio.control import Session
    from studio.headless import freeze, open_project, snapshot
    project=copy_template(APP/"examples/V2_J1_J2",folder/"V2 个人工程")
    def file_hashes():
        result={}
        for p in project.root.rglob("*"):
            if p.is_file():
                with p.open("rb") as f:
                    result[p.relative_to(project.root)]=file_digest(f,"sha256").hexdigest()
        return result
    files=file_hashes()
    external=folder/"自己的 Python 程序"
    external.mkdir()
    check=external/"采样与对照.py"
    check.write_text(CLIENT,encoding="utf8")
    client=invoke(check,[project.root],external)
    cmd=invoke(APP/"main.py",[project.root,"--cspace","--start-deg",*map(degrees,client["start"]),
                              "--end-deg",*map(degrees,client["end"]),"--samples",17],external)
    assert cmd["names"]==client["trace"]["names"]
    worst=0.
    for a,b in zip(cmd["line"]["samples"],client["trace"]["samples"],strict=True):
        worst=max(worst,dist(a["xyz"],b["xyz"]))
        assert dist(a["q"],b["q"])<1e-14 and a["blocked"]==b["blocked"] and a["contacts"]==b["contacts"]
    assert worst<1e-12
    with Session.load(project.root,render=False) as reference:
        reference.set_target("J1",.4)
        for _ in range(80):
            reference.step()
        direct=reference.state()
    last=client["last"]
    assert direct["time"]==last["time_s"] and direct["tip"]["pos"]==last["tip_world_m"]
    assert {n:j["value"] for n,j in direct["joints"].items()}==last["joints_rad"]
    demo=external/"本机例程.py"
    shutil.copyfile(APP/"tools/headless_example.py",demo)
    example=invoke(demo,[project.root/"project.json","--steps",35],external)
    assert example["executed_steps"]==35 and abs(example["feedback"]["time_s"]-.07)<1e-12
    assert files==file_hashes()
    with open_project(APP/"examples/bench") as bench:
        space=freeze(bench)
        adapted=snapshot(bench,names=space.names)
        assert set(adapted["joints_rad"])=={"shoulder","elbow"}
        try:
            snapshot(bench)
        except ValueError as exc:
            assert "shoulder" in str(exc) and "J1" in str(exc)
        else:
            raise AssertionError("不能把其他关节冒名标为 J1 / J2")
    return dict(independent_process=True,isolated=bool(client["isolated"]),lightweight_import=client["lightweight_import"],
                forbidden_image_imports=client["image_imports"],renderer_calls=client["renderer_calls"],
                file_and_directory_closed=client["closes"],steps=80,matched_feedback=last,
                frozen_after_close=True,cli_samples=17,max_cli_xyz_difference_m=worst,
                relocated_example_steps=35,unchanged_project_files=len(files),bench_joint_names=list(space.names))


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report",type=Path)
    args=parser.parse_args()
    os.environ["MUJOCO_GL"]="disable"
    with TemporaryDirectory(prefix="arm-external-client-") as temp:
        result=run(Path(temp))
    body=json.dumps(result,ensure_ascii=False,indent=2)
    if args.report:
        args.report.write_text(body+"\n",encoding="utf8")
    print(body)
