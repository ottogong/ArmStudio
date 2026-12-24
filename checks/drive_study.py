"""Integration of drive lab, saved studies, batch scanner and historical cases."""
import argparse
import csv
from hashlib import sha256
import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from studio import drivelab as lab, experiments
from studio.headless import open_project


def rejected(fn, *args):
    try:
        fn(*args)
    except ValueError:
        return
    raise AssertionError("invalid input accepted")


def study(folder, results, output):
    axes = {}
    for example in ("V2_J1_J2", "VirtualCartesian", "bench"):
        project = ROOT/"examples"/example
        with open_project(project) as arm:
            initial = arm.engine.data.qpos.tolist()
            gain = arm.engine.model.actuator_gainprm.copy()
            for info in lab.inspect(arm):
                cfg = lab.defaults(info)
                res = lab.compare(arm, cfg)
                modes = res["modes"]
                assert tuple(modes)==lab.MODES
                assert modes["kinematic"]["metrics"]["peak_error"] < 1e-10
                assert modes["nonideal"]["trace"] != modes["dynamic"]["trace"]
                assert not any(modes["nonideal"]["trace"]["saturation"])
                axes[example+"/"+info["name"]] = {k:v["metrics"] for k,v in modes.items()}
                assert len(json.dumps(res, allow_nan=False)) > 10000
                if example == "V2_J1_J2" and info["name"] == "J1":
                    path = lab.save(folder, res)
                    assert lab.load_config(path/"config.json") == cfg
                    assert lab.load_config(path/"result.json") == cfg
                    if output:
                        shutil.copyfile(path/"report.html",output/"drive.html")
                    html = (path/"report.html").read_text(encoding="utf8")
                    assert html.count("<svg ") == 4 and "https:" not in html
                    for chart in html.split("<svg ")[1:]:
                        ElementTree.fromstring("<svg "+chart.partition("</svg>")[0]+"</svg>")
                    with (path/"traces.csv").open(encoding="utf-8-sig", newline="") as file:
                        rows = list(csv.DictReader(file))
                        assert len(rows) == len(res["reference"]["t"])
                        assert float(rows[-1]["nonideal_position"]) == modes["nonideal"]["trace"]["position"][-1]
                    assert (path/"spectrum.csv").stat().st_size > 300
                    cfg["note"] = "<img src=x>"
                    cfg["sources"]["kp"]="measured"
                    small=lab.compare(arm,dict(cfg,settle=0),modes=("nonideal",))
                    target=lab.save(folder,small)
                    assert target != path and lab.load_config(target/"config.json")["sources"]["kp"]=="measured"
                    assert "<img" not in (target/"report.html").read_text(encoding="utf8")
                    for patch in (dict(kind="slide"),dict(axis="unknown"),dict(amplitude=9.),
                                  dict(seed=True),dict(sources={}),dict(kp=float("nan")),
                                  dict(stiffness=0),dict(static_friction=0),dict(frequency=500,shaper="ZVD")):
                        rejected(lab.compare,arm,dict(cfg,**patch))
                    calls = iter(range(10**6))
                    try:
                        lab.compare(arm,cfg,cancel=lambda:next(calls)>25)
                    except InterruptedError:
                        pass
                    else:
                        raise AssertionError("cancel ignored")
                assert initial == arm.engine.data.qpos.tolist() and arm.clock == 0
                assert (arm.engine.model.actuator_gainprm == gain).all()
    fit = lab.identify_csv(ROOT/"examples/drive_lab/ringdown.csv")
    assert fit["ok"] and abs(fit["frequency_hz"]-8)<1e-6 and abs(fit["damping_ratio"]-.05)<1e-6
    bad = folder/"invalid.csv"
    bad.write_text("t,position\n0,nan")
    rejected(lab.identify_csv,bad)
    results.update(axes=axes, synthetic_csv=fit)


def batch(folder, results, output):
    project = ROOT/"examples/V2_J1_J2"
    script = ROOT/"examples/experiments/drive.py"
    before = sha256((project/"project.json").read_bytes()).hexdigest()
    cfg = lab.defaults(lab.inspect(project)[0])
    params = {"backlash":[0., .004, .008], "kp":[20.,30.], "base":[cfg], "tolerance":[.003]}
    previous = None
    counts = []
    for workers in (1,3):
        root = experiments.run(directory=folder,script=script,project=project,count=2,seed=12345,
                               parameters=params,workers=workers,save_success=True)
        rows = sorted(experiments.results(root),key=lambda r:r["key"])
        assert len(rows)==12 and all(r["status"] in ("success","failure") for r in rows), rows[0]["reason"]
        assert len({r["inputs"]["noise_seed"] for r in rows})==2
        assert all(r["trajectory"] and r["metrics"]["duration_s"] == 2. for r in rows)
        summary = experiments.summary(root)
        counts.append(dict(workers=workers,elapsed_s=summary["elapsed_s"],success=summary["success"],
                           failure=summary["failure"]))
        current = [(r["inputs"],r["params"],r["output"],r["trajectory"]) for r in rows]
        if previous is not None:
            assert previous == current
        previous = current
    failed = next(r for r in rows if not r["success"])
    retry = experiments.run(experiments.replay(root,failed["key"]))
    record = next(experiments.results(retry))
    assert record["inputs"]==failed["inputs"] and record["output"]==failed["output"]
    assert before == sha256((project/"project.json").read_bytes()).hexdigest()
    report=experiments.export(root)
    if output:
        shutil.copyfile(report,output/"sweep.html")
    results.update(scans=counts, failed_replay=failed["key"], matched=12)


if __name__ == "__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--output", type=Path)
    args=parser.parse_args()
    if args.output:
        args.output.mkdir(parents=True,exist_ok=True)
    result={}
    with TemporaryDirectory() as tmp:
        study(Path(tmp),result,args.output)
        batch(Path(tmp),result,args.output)
    assert "PySide6" not in sys.modules
    if args.output:
        (args.output/"study.json").write_text(json.dumps(result,indent=2,ensure_ascii=False),
                                             encoding="utf8")
    print("PASS",len(result["axes"]), "axes", result["scans"],result["failed_replay"])
