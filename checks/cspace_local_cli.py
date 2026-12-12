"""用同一个项目在两个只计算入口、Python 和 CSV 中读取当前构型的世界切向量。"""
import argparse
import csv
from hashlib import sha256
import json
from math import radians
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.example_workspace import copy_template
from studio.headless import advance_steps,freeze,open_project,save_checkpoint,snapshot


def check(folder):
    py=Path(sys.executable)
    if py.name.lower()=="pythonw.exe":
        py=py.with_name("python.exe")
    cwd=folder/"另一个工作目录"
    cwd.mkdir()
    proj=copy_template(ROOT/"examples/V2_J1_J2",folder/"独立 V2 双轴").root
    cp=folder/"运动中的姿态.armstate"
    original=(proj/"project.json").read_bytes()
    with open_project(proj) as arm:
        by_angle=freeze(arm).local_mapping({"J2":radians(95),"J1":radians(30)})
        arm.set_target("J1",.8)
        advance_steps(arm,87)
        before=snapshot(arm)
        space=freeze(arm)
        direct=space.local_mapping()
        assert snapshot(arm)==before
        save_checkpoint(arm,cp)
    def call(exe,*args,ok=True):
        r=subprocess.run([py,"-B","-X","utf8",*exe,*args],cwd=cwd,
                env=dict(os.environ,ARMSTUDIO_SETTINGS_DIR=str(folder/"配置"),QT_QPA_PLATFORM="absent",
                         DISPLAY="",MUJOCO_GL="disable",PYTHONIOENCODING="utf8"),
                capture_output=True,timeout=30)
        assert (r.returncode==0)==ok,(r.args,r.returncode,r.stderr[-1300:])
        if not ok:
            assert not r.stdout and b"Traceback" not in r.stderr
        return r.stdout
    full=[ROOT/"main.py",proj,"--cspace"]
    compute=[ROOT/"tools/compute_console.py","space",proj]
    out=cwd/"姿态.json"
    table=cwd/"切向.csv"
    full_raw=call(full,"--local","--from-checkpoint",cp)
    assert full_raw==call(compute,"--local","--from-checkpoint",cp)
    restored=json.loads(full_raw)
    assert restored.pop("snapshot_time_s")==before["time_s"] and restored==direct
    assert call(full,"--local","--start-deg","30","95","--output",out,"--csv",table)==b""
    assert out.read_bytes()==call(compute,"--local","--start-deg","30","95")
    saved=json.loads(out.read_bytes())
    assert saved.pop("snapshot_time_s")==0 and saved==by_angle
    with table.open(encoding="utf-8-sig",newline="") as f:
        rows=list(csv.DictReader(f))
    assert len(rows)==2
    for i,row in enumerate(rows):
        name=row["joint"]
        assert name==saved["names"][i] and float(row["angle_rad"])==saved["q_rad"][i]
        assert [float(row[key]) for key in ("dx_mm_per_deg","dy_mm_per_deg","dz_mm_per_deg")]==saved["tangent_mm_per_deg"][name]
    prior=(out.read_bytes(),table.read_bytes())
    bad=[["--grid","3","3"],["--end-deg","10","80"],["--samples","5"],["--compare-paths"],
         ["--route","某条线.armroute"],["--start-deg","30","0"],["--start-deg","nan","95"]]
    for extras in bad:
        call(full,"--local","--overwrite","--output",out,"--csv",table,*extras,ok=False)
        assert (out.read_bytes(),table.read_bytes())==prior
    call(full,"--local","--output",proj/"project.json","--overwrite",ok=False)
    assert original==(proj/"project.json").read_bytes()
    return dict(kept_project_manifest=True,kept_prior_outputs_on_error=len(bad),same_bytes_both_cli=True,
                snapshot_time_s=before["time_s"],mapping_equals_in_process=True,
                current_pose=direct,example=by_angle,csv=rows,stdout_sha256=sha256(full_raw).hexdigest())


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report",type=Path)
    args=parser.parse_args()
    with TemporaryDirectory(prefix="端面每度切向量 ") as tmp:
        data=check(Path(tmp))
    s=json.dumps(data,ensure_ascii=False,indent=2)
    if args.report:
        args.report.write_text(s+"\n","utf8")
    print(s)
