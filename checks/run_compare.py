"""用真实台架 A/B 消融实验及人工时间戳边界验证两次运行对照。"""
import argparse
import csv
import json
from math import degrees, isclose, sqrt
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from threading import Event

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from studio.control import Session
from studio.motion_replay import MotionReplay, start_metadata
from studio.project import Project
from studio.run_compare import compare, export_csv, load_run, options
from studio.teach import sample_fields, write_event

ASSETS = ROOT/"assets/comparison"
PAIR = ("cube","paddle")


def run_trial(project_root, output, gain, *, clock=None):
    project = Project.open(ROOT/"examples/bench").save_as(project_root)
    robot = project.root/project.data["robot"]
    content = robot.read_text(encoding="utf8")
    nominal = 'joint="shoulder" kp="18"'
    assert content.count(nominal) == 1
    robot.write_text(content.replace(nominal,f'joint="shoulder" kp="{gain}"'),encoding="utf8")
    with Session(project) as arm, output.open("x", encoding="utf8") as f:
        write_event(f,0,"start",script="台架肩轴增益实验", experiment=dict(shoulder_kp=gain),
                    **start_metadata(arm.engine,output))
        write_event(f,0,"sample",**sample_fields(arm))
        # 0.200 s 开始同一条光滑推块轨迹，0.850 s 到达 0.45 rad，之后保持。
        for tick in range(1,901):
            if tick == 101:
                if clock is None:
                    arm.schedule([(.65,{"shoulder":.45,"elbow":0.})])
                else:
                    origin=arm.clock
            if clock and 100<tick<=425:
                # Drive the physics backend directly with the analytic command.
                # The bundled recordings predate the change to relative physical ticks.
                elapsed=((tick-100)*arm.dt if clock=="relative_ticks" else arm.clock+arm.dt-origin)
                t=min(elapsed/.65,1.)
                arm.engine.set_target("shoulder",t*t*(3-2*t)*.45 if t<1. else .45)
                arm.engine.set_target("elbow",0.)
            arm.step()
            if tick % 10 == 0:
                write_event(f,arm.clock,"sample",**sample_fields(arm))
        write_event(f,arm.clock,"end",result="脚本完成")


def boundary_checks(temp):
    def write_fixture(name, rows):
        stream = temp/name
        stream.write_text("\n".join(json.dumps(r) for r in rows)+"\n",encoding="utf8")
        return load_run(stream)
    def sample(t, value, kind="hinge", contacts=()):
        return dict(t=t,event="sample",joints={"j":{"kind":kind,"target":1,"value":value}},
                    contacts=[dict(a=a,b=b) for a,b in contacts])
    a = write_fixture("time-a.jsonl", [sample(0,10),dict(t=0,event="reset"),sample(9,-10),
                      sample(9,0),sample(9.1,.1,contacts=[PAIR]),sample(9.2,.2),sample(10.2,1.2),
                      sample(10.3,1.3),sample(10.4,1.4)])
    b = write_fixture("time-b.jsonl",[sample(20,0),sample(20.15,.15,contacts=[PAIR]),
                      sample(20.25,.25),sample(20.8,.8),sample(21.3,1.3)])
    assert len(a.segments) == 2 and a.segments[1].samples[0]["joints"]["j"]["value"] == 0
    start = compare(a,1,b,0,"joint:j")
    r = next(row for row in start.points if row["t"] == .15)
    assert r["b"]["observed"] and not r["a"]["observed"] and isclose(r["a"]["feedback"],degrees(.15))
    hole = next(row for row in start.points if row["t"] == .8)
    assert hole["a"]["feedback"] is None and hole["delta"] is None
    contact = compare(a,1,b,0,"contact:cube|paddle",alignment="contact",contact=PAIR)
    assert contact.anchors == (9.1,20.15) and contact.overlap[0] == -.1
    assert all(p["a"]["feedback"] is None for p in contact.points if not p["a"]["observed"])
    manual = compare(a,1,b,0,"joint:j",alignment="manual",anchors=(9.2,20.8))
    assert manual.overlap == (-.2,.5)
    assert manual.metrics["a"]["end"] is None and manual.metrics["delta"]["end"] is None
    interrupted = compare(a,1,a,1,"joint:j")
    marker = next(p for p in interrupted.points if p["gap_marker"])
    assert all(marker[s]["feedback"] is None and not marker[s]["observed"] for s in ("a","b"))
    assert interrupted.metrics["a"]["n"] == len(a.segments[1].samples)
    flag = Event()
    flag.set()
    try:
        load_run(a.path,cancelled=flag)
    except InterruptedError:
        pass
    else:
        raise AssertionError("运行加载应可取消")
    class CancelDuringRead(Event):
        def __init__(self, after):
            super().__init__()
            self.remaining = after
        def is_set(self):
            self.remaining -= 1
            if self.remaining <= 0:
                self.set()
            return super().is_set()
    for fn, args in ((options,()),(compare,("joint:j",))):
        flag = CancelDuringRead(4 if fn is options else 24)
        try:
            fn(a,1,b,0,*args,cancelled=flag)
        except InterruptedError:
            pass
        else:
            raise AssertionError("运行对照分析应响应计算期间的取消")
    wrong = write_fixture("different-unit.jsonl",[sample(0,0,"slide"),sample(.5,1,"slide")])
    assert not any(k.startswith("joint:") for k in options(a,1,wrong,0)["signals"])
    assert "缺少" in " ".join(options(a,1,b,0)["warnings"])
    try:
        compare(a,1,b,0,"joint:j",alignment="contact",contact=("missing","paddle"))
    except ValueError:
        pass
    else:
        raise AssertionError("未观测的接触不能作为对齐基准")
    return dict(duplicate_last_observation=True,reset_isolated=True,gap_not_interpolated=True,
                shared_gap_plot_break=True,load_cancelled=True,options_and_comparison_cancelled=True,
                mismatched_units_rejected=True,manual_overlap=manual.overlap,
                first_contact_anchors=contact.anchors)


def evaluate(folder, temp):
    runs = [load_run(folder/f"bench-kp{gain}.jsonl") for gain in (18,4)]
    a,b = runs
    assert a.manifest and b.manifest and a.model_sha256 != b.model_sha256
    choices = options(a,0,b,0)
    assert {"joint:shoulder","tip:x","object:cube:y","contact:cube|paddle"} <= choices["signals"].keys()
    assert PAIR in choices["contacts"]
    result = compare(a,0,b,0,"joint:shoulder")
    for src, side in zip(runs,("a","b")):
        rows = [json.loads(s) for s in src.path.read_text(encoding="utf8").splitlines()]
        angles = [r["joints"]["shoulder"] for r in rows if r["event"]=="sample"]
        errors = [degrees(j["target"]-j["value"]) for j in angles]
        assert isclose(sqrt(sum(v*v for v in errors)/len(errors)),result.metrics[side]["rms"])
        assert isclose(max(map(abs, errors)),result.metrics[side]["peak"])
        assert isclose(errors[-1],result.metrics[side]["end"])
        replay = MotionReplay(src.path)
        try:
            replay.seek(0,replay.times(0)[-1])
            assert replay.state()["display_time"] == 1.8
        finally:
            replay.close()
    assert result.metrics["b"]["rms"] > 2*result.metrics["a"]["rms"]
    assert all(p["a"]["target"] == p["b"]["target"] for p in result.points)
    aligned = compare(a,0,b,0,"joint:shoulder",alignment="contact",contact=PAIR)
    assert aligned.anchors[0] != aligned.anchors[1]
    path = temp/"tracking.csv"
    export_csv(path,result)
    with path.open(encoding="utf-8-sig",newline="") as f:
        csv_rows = list(csv.DictReader(f))
    assert len(csv_rows) == len(result.points) and csv_rows[-1]["a_observed"] == "True"
    cube = compare(a,0,b,0,"object:cube:y")
    shifts = [cube.points[-1][side]["feedback"]-cube.points[0][side]["feedback"] for side in ("a","b")]
    return dict(model_sha256=[a.model_sha256,b.model_sha256],kp=[18,4],
                dt_s=.002,recorded_period_s=.02,samples=len(csv_rows),target_stream_identical=True,
                overlap_s=result.overlap,shoulder_deg=result.metrics,first_contact_s=aligned.anchors,
                cube_y_displacement_mm=shifts,both_logs_replay=True,csv_data_rows=len(csv_rows))


def main(create):
    with TemporaryDirectory() as tempdir:
        temp = Path(tempdir)
        trials = temp/"trials"
        trials.mkdir()
        for gain in (18,4):
            run_trial(temp/f"project{gain}",trials/f"bench-kp{gain}.jsonl",gain)
        fresh = evaluate(trials,temp)
        if create:
            if ASSETS.exists():
                raise FileExistsError(f"{ASSETS} 已存在，已保留原基线")
            shutil.copytree(trials,ASSETS)
        frozen = evaluate(ASSETS,temp)
        def observations(folder,g):
            out=[]
            for line in (folder/f"bench-kp{g}.jsonl").read_bytes().splitlines():
                r=json.loads(line)
                if r.get("event")=="sample":
                    out.append((r["t"],r["qpos"],r["tip"]["pos"],r["objects"],
                                [(n,j["target"],j["value"]) for n,j in sorted(r["joints"].items())],
                                [(c["a"],c["b"]) for c in r["contacts"]]))
            return out
        for style in ("relative_ticks","accumulated_clock"):
            oracle=temp/style
            oracle.mkdir()
            for g in (18,4):
                run_trial(temp/f"{style}-{g}",oracle/f"bench-kp{g}.jsonl",g,clock=style)
                if style=="relative_ticks":
                    assert observations(oracle,g)==observations(trials,g),f"{g}: 当前调度与逐步解析目标不同"
        archive_style=next((style for style in ("relative_ticks","accumulated_clock")
                            if all(observations(temp/style,g)==observations(ASSETS,g) for g in (18,4))),None)
        assert archive_style is not None,"没有时钟定义能逐样本复现原始两份归档"
        assert evaluate(temp/archive_style,temp)==frozen,"归档指标与独立逐步复算不同"
        assert fresh["model_sha256"]==frozen["model_sha256"]
        shutil.copyfile(temp/"tracking.csv", ROOT/"evidence/run-compare-shoulder.csv")
        damaged = temp/"damaged"
        damaged.mkdir()
        partial = damaged/"run.jsonl"
        shutil.copyfile(ASSETS/"bench-kp18.jsonl", partial)
        incomplete = load_run(partial)
        assert not incomplete.manifest and any("缺少" in msg for msg in incomplete.warnings)
        archive = json.loads(partial.read_text(encoding="utf8").splitlines()[0])["motion"]["archive"]
        (damaged/archive).parent.mkdir()
        (damaged/archive).write_bytes(b"invalid model fixture")
        corrupt = load_run(partial)
        assert not corrupt.manifest and any("指纹" in msg for msg in corrupt.warnings)
        frozen["missing_or_corrupt_archive_disables_3d"] = True
        data = dict(trials=frozen, timing=boundary_checks(temp),archived_command_clock=archive_style,
                    current_command_clock="relative_ticks",exact_sample_checks_per_gain=91)
        file = ROOT/"evidence/run-compare.json"
        file.write_text(json.dumps(data,indent=2,ensure_ascii=False)+"\n",encoding="utf8")
        print(file.read_text(encoding="utf8"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--create-example",action="store_true",help="只在目录不存在时写入新基线")
    main(parser.parse_args().create_example)
