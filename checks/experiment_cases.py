"""覆盖跨进程种子、独立快照、故障恢复、物理和历史对照。所有输入均在临时目录内。"""
import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio import experiments as e
from studio.experiments.analysis import paired
from studio.experiments.storage import jobs
from studio.experiments.report import export

EXAMPLES = ROOT/"examples/experiments"
USER = '''import random
import numpy as np
from helper import seen

def generate(case):
    return {"value": random.random(), "n": int(np.random.randint(0, 100))}

def run(arm, case):
    assert arm is None
    seen.append(1)
    assert len(seen)==1
    case.log(case.seed)
    case.record(case.inputs)
    return [case.inputs.pop("n"), np.random.random()]

def evaluate(arm, case):
    ok = case.output[0] > 45
    return {"success":ok, "reason":"" if ok else "too low", "n":case.output[0]}
'''


def run(**opts):
    root = e.run(**opts)
    meta = e.load(root)
    rows = sorted(e.results(root), key=lambda r:r["key"])
    assert len(rows)==meta["total"]==meta["completed"] and meta["status"]=="completed"
    assert len({r["key"] for r in rows})==len(rows)
    for r in rows:
        assert r["status"] in ("success","failure"), r["traceback"] or r["reason"]
    summary = dict(count=len(rows), workers=meta["workers"], states=dict(Counter(r["status"] for r in rows)),
                   elapsed_s=meta["elapsed_s"], result_bytes=(root/"results.jsonl").stat().st_size)
    return root,rows,summary


def reproducible(tmp,report):
    here = tmp/"user"
    here.mkdir()
    script=here/"example.py"
    script.write_text(USER,encoding="utf8")
    (here/"helper.py").write_text("seen = []\n",encoding="utf8")
    first=e.create(tmp,script=script,count=1000,workers=1,seed=12345,seeds={128:583928},warmup=1)
    second=e.copy_config(first,workers=3,save_success=True)
    script.write_text('raise AssertionError("new file should not be read")',encoding="utf8")
    a,ra,report["single"]=run(root=first)
    b,rb,report["parallel"]=run(root=second)
    assert ra[127]["seed"]==583928
    def stable(row):
        return [row[k] for k in ("key","seed","inputs","output","metrics","success","log")]
    assert all(stable(i)==stable(j) for i,j in zip(ra,rb))
    assert all(r["inputs"].get("n") is not None for r in ra)
    assert all(bool(r["trajectory"]) != r["success"] for r in ra)
    assert all(r["trajectory"] for r in rb)
    report["matched_inputs"]=len(rb)
    failed = [r for r in ra if not r["success"]][:4]
    for r in failed:
        e.annotate(a,r["key"],tags=["boundary"],note="check again",favorite=True,regression=True)
    hist,reproduced,_=run(root=e.replay(a,failed[0]["case_id"]))
    assert stable(reproduced[0])==stable(failed[0])
    corrected=here/"fix.py"
    corrected.write_text('def run(arm,case):\n    case.finish(True, n=case.inputs["n"])\n',encoding="utf8")
    fixed,now,report["regression"]=run(root=e.regression(a,script=corrected))
    match=paired(now,failed)
    assert match["improved"]==4 and match["matched"]==4
    assert e.load(fixed)["source_id"]==e.load(a)["id"]
    assert e.verify(a)["total"]==1000
    html=export(fixed,compare=a)
    assert html.is_file() and len(html.read_bytes())>500
    assert fixed in e.history(tmp) and hist in e.history(tmp)
    assert e.annotations(a)[failed[0]["key"]]["note"]=="check again"
    report["regression"]["improved"]=match["improved"]
    assert all(not r["success"] for r in e.results(a) if r["key"] in e.annotations(a))


def comparison(tmp,report):
    algorithms={"Dijkstra":EXAMPLES/"search.py","A*":EXAMPLES/"astar.py"}
    options=dict(count=30,parameters={"size":[16,24],"density":{"start":.2,"stop":.3,"step":.1}},
                 algorithms=algorithms,repeats=2)
    assert e.workload(**options)==480
    folder,rows,report["search"]=run(directory=tmp,script=EXAMPLES/"search.py",**options,
                                     seed=12345,workers=3)
    by_key={r["key"]:r for r in rows}
    assert set(by_key)=={j["key"] for j in jobs(e.load(folder))}
    for r in rows:
        match=by_key[r["key"].rsplit("-",1)[0]+"-1"]
        assert r["inputs"]==match["inputs"] and r["success"]==match["success"]
        assert r["metrics"]["verified"]==1
        assert r["metrics"].get("cost")==match["metrics"].get("cost")
    for name in algorithms:
        values=[r["metrics"]["expanded"] for r in rows if r["algorithm"]==name]
        report["search"][name] = sum(values)/len(values)
    folder,rows,report["sorting"]=run(directory=tmp,script=EXAMPLES/"sorting.py",count=50,
                                       seed=12345,workers=2,parameters={"clearance":[0,1]})
    failed=next(r for r in rows if not r["success"])
    hist,again,_=run(root=e.replay(folder,failed))
    assert again[0]["inputs"]==failed["inputs"] and again[0]["reason"]==failed["reason"]
    assert len(again[0]["inputs"]["blocks"])==9


def physical(tmp,report):
    project=ROOT/"examples/V2_J1_J2"
    before=sha256((project/"project.json").read_bytes()).digest()
    folder,rows,report["physics"]=run(directory=tmp,script=EXAMPLES/"reach.py",count=16,
        project=project,seed=12345,workers=2,parameters={"radius":[.45,.65]})
    assert any(r["simulation_s"]>1.8 for r in rows)
    assert before==sha256((project/"project.json").read_bytes()).digest()
    report["physics"]["simulation_s"]=sum(r["simulation_s"] for r in rows)
    assert e.verify(folder)["project"]=="project"
    assert e.summary(folder)["completed"] == 32
    assert e.export(folder).is_file()
    try:
        e.create(project/"runs", script=EXAMPLES/"reach.py",project=project)
    except ValueError:
        pass
    else:
        raise AssertionError("accepted nested experiment output")


def guards(tmp):
    script=tmp/"guard.py"
    script.write_text('''def run(arm,case):
    from studio.hardware.service import HardwareService
    HardwareService().connect()
''',encoding="utf8")
    root=e.run(directory=tmp,script=script,count=1,workers=1)
    bad=next(e.results(root))
    assert bad["status"]=="error" and "experiment_offline" in bad["traceback"],bad
    script.write_text('def generate(case):\n    raise ValueError("generator failed")\n',encoding="utf8")
    root=e.run(directory=tmp,script=script,count=1,workers=1)
    r=next(e.results(root))
    again=next(e.results(e.run(e.replay(root,r))))
    assert not r["inputs_ready"] and again["status"]=="error" and r["reason"]==again["reason"]
    for kwargs in (dict(count=10**6,repeats=2),dict(count=True),dict(count=0),
                   dict(count=1,parameters={"bad":{"start":.1,"stop":.2,"step":0}})):
        try:
            e.workload(**kwargs)
        except ValueError:
            pass
        else:
            raise AssertionError(kwargs)


def versions(tmp):
    # 在同一解释器运行两个同名脚本和同名依赖，生成与评价属于旧快照。
    for folder in ("old", "new"):
        scripts = tmp/folder
        scripts.mkdir()
        (scripts/"helper.py").write_text(f"version = {folder!r}\n", encoding="utf8")
        code = "import helper\ndef run(arm,case):\n    return helper.version\n"
        if folder == "old":
            code += ("def evaluate(arm, case):\n    import helper\n"
                     "    return {'success': True, 'evaluator':helper.version}\n")
        (scripts/"main.py").write_text(code, encoding="utf8")
    root, rows, _ = run(directory=tmp, script=tmp/"old/main.py", count=3, workers=1)
    changed = e.replay(root,rows[1],script=tmp/"new/main.py")
    new, current, _ = run(root=changed)
    assert current[0]["output"] == "new" and current[0]["metrics"]["evaluator"] == "old"
    meta = e.load(new)
    replica = e.copy_config(new, **{k:meta[k] for k in ("count","seed","seeds","parameters","repeats")})
    assert e.load(replica)["total"] == 1
    assert next(jobs(e.load(replica)))["case_id"] == rows[1]["case_id"]


def isolation(tmp):
    here = tmp/"isolated"
    here.mkdir()
    script = here/"relative.py"
    script.write_text("""from pathlib import Path
def generate(case):
    stamp = Path("round.txt")
    fresh = not stamp.exists()
    stamp.write_text("set")
    return {"fresh":fresh}
def run(arm, case):
    return case.inputs["fresh"] and Path("round.txt").is_file()
""", encoding="utf8")
    for workers in (1, 3):
        folder, rows, _ = run(directory=tmp, script=script, count=9, warmup=1, seed=10, workers=workers)
        assert all(r["success"] for r in rows)
        (folder/"scripts/0/extra.py").write_text("pass")
        try:
            e.verify(folder)
        except ValueError as exc:
            assert "extra.py" in str(exc)
        else:
            raise AssertionError("未拒绝快照外的附加模块")


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--report",type=Path)
    args=parser.parse_args()
    report={}
    with TemporaryDirectory() as tmp:
        for fn in (reproducible,comparison,physical):
            fn(Path(tmp),report)
            print(fn.__name__, "OK", flush=True)
        guards(Path(tmp))
        versions(Path(tmp))
        isolation(Path(tmp))
    assert "PySide6" not in sys.modules
    print(json.dumps(report,ensure_ascii=False))
    if args.report:
        args.report.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf8")
