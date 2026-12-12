"""用两个真实进程比较批量候选姿态与逐点查询，核对可用能力、索引和不可改变的现场。"""
import argparse
import json
from math import cos,radians,sin
from pathlib import Path
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.example_workspace import copy_template
from studio.scene import make_object
from studio.step_client import StepClient,StepRequestError


def run(tmp,install,pwsh=None):
    project=copy_template(ROOT/"examples/V2_J1_J2",tmp/"任意候选姿态")
    post=make_object("arc_post","obstacle")
    post.update(pos=[.30*cos(radians(10)),-.15+.30*sin(radians(10))+.244,.12],size=[.008,.008,.08])
    project.data["scene"].append(post)
    project.save()
    options={"runtime":install or sys.executable}
    if not install:options["app_dir"]=ROOT
    with StepClient(project.root,**options) as client:
        info=client.describe()
        assert "probe_many" in info["operations"] and info["max_probes_per_request"]==256
        state=client.step(37,{"J1":.65,"J2":1.53})
        # An intentionally non-linear trial sequence with duplicate points and a return to its start.
        qs=[{"J1":radians(-35+i*90/180),"J2":radians(80+2*sin(i*.09))} for i in range(181)]
        qs.extend([dict(qs[90]),dict(qs[90]),dict(qs[0])])
        one=[]
        many=[]
        for _ in range(4):
            start=perf_counter()
            singles=[client.probe(q) for q in qs]
            one.append(1000*(perf_counter()-start))
            start=perf_counter()
            multi=client.probe_many(qs)
            many.append(1000*(perf_counter()-start))
            assert multi["samples"]==singles
        blocked=[i for i,r in enumerate(singles) if r["blocked"]]
        assert blocked and multi["blocked_count"]==len(blocked) and multi["first_blocked_index"]==blocked[0]
        assert multi["time_s"]==state["time_s"] and multi["step_index"]==37
        full=[dict(qs[i%len(qs)]) for i in range(256)]
        with_jac=client.probe_many(full,differential=True)
        assert all(r["differential"]["rank"]==2 and r["step_index"]==37 for r in with_jac["samples"])
        assert all(with_jac["samples"][i]==client.probe(full[i],differential=True) for i in (0,2,177,255))
        good=client.probe_many([qs[0]])
        assert good["first_blocked_index"] is None and good["blocked_count"]==0
        errors={}
        for desc,qs2,opts in (("empty",[],{}),("over_limit",full+[qs[0]],{}),
                              ("bad_axis",[qs[0],{"J1":0,"other":0}],{}),
                              ("bad_late_pose",[*full[:-1],{"J1":200.,"J2":.5}],{}),
                              ("bad_differential",[qs[0]],dict(differential="yes"))):
            try:client.probe_many(qs2,**opts)
            except StepRequestError as exc:
                assert exc.code=="invalid_request",exc
                errors[desc]=str(exc)
            else:raise AssertionError(desc)
        assert "[255]" in errors["bad_late_pose"] and "[1]" in errors["bad_axis"]
        assert state==client.observe() and good==client.probe_many([qs[0]])
        moved=client.step(22,{"J1":.8})
        after=client.probe_many([qs[-1],qs[0]])
        assert moved["step_index"]==59 and after["step_index"]==59 and moved==client.observe()
        valid_request=dict(op="probe_many",poses_rad=qs[:2],differential=True)
        valid_reply=dict(ok=True,id=1,result=with_jac)
    # Real Windows JSON Schema validator on the public wire shape. The application does not require it.
    validator=None
    if sys.platform=="win32":
        import os,shutil
        installed=Path(os.environ.get("ProgramFiles",""))/"PowerShell/7/pwsh.exe"
        ps=pwsh or shutil.which("pwsh") or (str(installed) if installed.is_file() else None)
    else:
        ps=None
    if ps:
        (tmp/"r.json").write_text(json.dumps(valid_request),"utf8")
        (tmp/"s.json").write_text(json.dumps(valid_reply),"utf8")
        valid_reply["result"]["samples"][0]["q_rad"].pop("J1")
        (tmp/"bad.json").write_text(json.dumps(valid_reply),"utf8")
        base=Path(install) if install else ROOT
        files=[base/"studio/contracts"/("steps-v1-"+k+".schema.json") for k in ("request","reply")]
        script="""param()
$ErrorActionPreference='Stop'
function Test-ArmStudioWireFile([string]$file,[string]$schema){
 return Test-Json -Json (Get-Content -Raw -LiteralPath $file) -SchemaFile $schema -ErrorAction SilentlyContinue
}
if (!(Test-ArmStudioWireFile 'r.json' $env:TEST_REQ) -or !(Test-ArmStudioWireFile 's.json' $env:TEST_REP) -or (Test-ArmStudioWireFile 'bad.json' $env:TEST_REP)){exit 3}
"""
        out=subprocess.run([ps,"-NoProfile","-NonInteractive","-Command",script],cwd=tmp,
                           env=dict(os.environ,TEST_REQ=str(files[0]),TEST_REP=str(files[1])),capture_output=True,timeout=45)
        assert out.returncode==0,out.stderr.decode("utf8","replace")
        validator="PowerShell Test-Json"
    return dict(points_per_batch=len(qs),identical_to_individual=True,blocked=len(blocked),first_blocked=blocked[0],
                max_count=256,median_individual_ms=round(median(one),3),median_batch_ms=round(median(many),3),
                max_differential_rows=256,unmodified_live_observation=True,valid_after_errors=True,errors=errors,
                schema_validator=validator,clock_steps=[37,59],hardware=False)


if __name__=="__main__":
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--install",type=Path)
    ap.add_argument("--pwsh",type=Path,help="可选的外部 JSON Schema 检查器（PowerShell 7）")
    ap.add_argument("--report",type=Path)
    a=ap.parse_args()
    with TemporaryDirectory(prefix="ArmStudio-batch-probe-") as d:
        r=run(Path(d),a.install,a.pwsh)
    txt=json.dumps(r,ensure_ascii=False,indent=2)+"\n"
    if a.report:a.report.write_text(txt,encoding="utf8")
    print(txt)
