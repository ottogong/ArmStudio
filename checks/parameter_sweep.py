"""真实项目脚本、增益/场景实参、迁移、取消、错误及原工程隔离。"""
import argparse
import hashlib
import json
from math import isclose
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Timer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.motion_replay import MotionReplay
from studio.parameter_sweep import parameters,read_experiment,run_sweep
from studio.project import Project
from studio.run_compare import compare,load_run

ASSET = ROOT/"assets/experiments/bench-push"


def hash_tree(root):
    return {p.relative_to(root).as_posix():hashlib.sha256(p.read_bytes()).hexdigest()
            for p in root.rglob("*") if p.is_file() and "experiments" not in p.relative_to(root).parts}


def script(project,name,body):
    rel = f"scripts/{name}.py"
    (project.root/rel).write_text(body,encoding="utf8")
    project.data["scripts"].append(rel)
    project.save()
    return rel


def run(temp,create):
    p = Project.open(ROOT/"examples/bench").save_as(temp/"bench")
    (p.root/"runs").mkdir(exist_ok=True)
    (p.root/"runs"/"preserve.jsonl").write_text("baseline sentinel",encoding="utf8")
    (p.root/"scripts"/"sweep_helper.py").write_text("def angle(): return 0.23\n",encoding="utf8")
    sr = script(p,"local","from sweep_helper import angle\narm.wait(.1)\narm.set_target('shoulder',angle())\n"
                "while arm.state()['time'] < .13:\n    pass\narm.wait(.15)\n")
    fail = script(p,"raises","arm.wait(.1)\nraise RuntimeError('试次标记错误')\n")
    busy = script(p,"busy","print('进入纯计算')\nwhile True:\n    pass\n")
    choices = parameters(p)
    assert list(choices)==["kp:shoulder","kp:elbow","mass:cube","friction:cube"]
    assert choices["kp:shoulder"].value==18
    before = hash_tree(p.root)
    cmd = [sys.executable,"-m","studio.parameter_sweep",str(p.root),"--script","scripts/03_push.py",
           "--parameter","kp:shoulder","--values","18","4","9","--metric","shoulder"]
    result = subprocess.run(cmd,cwd=ROOT,capture_output=True,text=True,encoding="utf8",timeout=60)
    assert result.returncode==0,result.stderr
    path = Path(result.stdout.strip())
    experiment = read_experiment(path)
    trials = experiment["trials"]
    assert experiment["status"]=="completed" and all(t["status"]=="success" for t in trials)
    assert not (path.parent/"source/runs").exists() and not (path.parent/"source/experiments").exists()
    assert len({t["model_sha256"] for t in trials})==3
    assert [t["value"] for t in trials]==[18,4,9]
    rms = [t["metrics"]["rms"] for t in trials]
    assert rms[0] < rms[2] < rms[1]
    runs = [load_run(path.parent/t["log"]) for t in trials]
    comparison = compare(runs[0],trials[0]["metrics"]["segment"],runs[1],trials[1]["metrics"]["segment"],"joint:shoulder")
    assert all(p["a"]["target"]==p["b"]["target"] for p in comparison.points)
    moved = temp/"relocated"
    shutil.copytree(path.parent,moved)
    for t in read_experiment(moved/"manifest.json")["trials"]:
        replay = MotionReplay(moved/t["log"])
        try:
            assert replay.info["sha256"]==t["model_sha256"]
        finally:
            replay.close()
    if create:
        # 发布的是原始台架正常脚本。移除仅用于本检查的辅助/失败脚本，保持 manifest 的来源一致。
        clean = Project.open(ROOT/"examples/bench").save_as(temp/"clean")
        clean_path=run_sweep(clean,"scripts/03_push.py","kp:shoulder",[18,4,9],"shoulder")
        shutil.copytree(clean_path.parent,ASSET)
    for key,values in (("mass:cube",[.03,.14,.03]),("friction:cube",[.1,.7])):
        other = read_experiment(run_sweep(p,sr,key,values,"elbow"))
        assert other["status"]=="completed"
        assert len({t["model_sha256"] for t in other["trials"]})==2
        if values[0]==values[-1]:
            assert other["trials"][0]["metrics"]==other["trials"][-1]["metrics"]
    failures = read_experiment(run_sweep(p,fail,"kp:shoulder",[18,4],"shoulder"))
    assert failures["status"]=="completed_with_errors"
    assert all(t["status"]=="failed" and "试次标记错误" in t["reason"] and t["log"] for t in failures["trials"])
    stop = Event()
    def interrupt(path,data):
        trial = data["trials"][0]
        if trial["status"]=="running":
            Timer(.65,stop.set).start()
    cancelled = read_experiment(run_sweep(p,busy,"kp:shoulder",[7,8],"shoulder",stop=stop,notify=interrupt))
    assert cancelled["status"]=="cancelled"
    assert [t["status"] for t in cancelled["trials"]]==["cancelled","skipped"]
    assert cancelled["trials"][0]["log"]
    assert hash_tree(p.root)==before
    stock = read_experiment(ASSET/"manifest.json")
    assert all(isclose(t["metrics"]["rms"],v,abs_tol=1e-12) for t,v in zip(stock["trials"],rms))
    return dict(script=experiment["script"],step_s=experiment["timestep"],kp=[18,4,9],
                rms_deg=rms,peak_deg=[t["metrics"]["peak"] for t in trials],
                cube_displacement_mm=[t["metrics"]["object_displacement_mm"]["cube"] for t in trials],
                samples=[t["metrics"]["samples"] for t in trials],trials_replayed=3,
                model_fingerprints=[t["model_sha256"] for t in trials],identical_targets=True,
                mass_and_friction_compiled=True,repeated_value_same_archive_and_metrics=True,project_files_unchanged=True,
                project_helper_import=True,feedback_polling_advances=True,failure_kept_logs=True,
                cancel_states=["cancelled","skipped"])


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--create-example",action="store_true")
    args=parser.parse_args()
    with TemporaryDirectory() as d:
        report=run(Path(d),args.create_example)
    dump=json.dumps(report,ensure_ascii=False,indent=2)
    (ROOT/"evidence/parameter-sweep.json").write_text(dump+"\n",encoding="utf8")
    print(dump)
