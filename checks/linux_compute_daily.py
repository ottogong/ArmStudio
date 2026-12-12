"""用已归档的模型和计算命令检查关节分类、软件手柄输入带、大路线导出和离线 HTML。"""
import argparse
import csv
from hashlib import sha256
from html.parser import HTMLParser
import json
from math import degrees, dist, isclose
import os
from pathlib import Path
import subprocess
import sys


def models(app):
    sys.path.insert(0, str(app))
    from studio.configuration_space import default_axes
    from studio.headless import advance_steps, freeze, open_project
    result = {}
    for name in ("Arm500_R2", "pose_stage", "xy_obstacle"):
        with open_project(app/"examples"/name) as s:
            joints = s.joints()
            kinds = {n:v["kind"] for n,v in joints.items()}
            passive = [n for n,v in joints.items() if v["target"] is None]
            axes = list(default_axes(s.engine))
            if name != "xy_obstacle":
                space = freeze(s)
                xyz = space.point(space.start)["xyz"]
                assert dist(xyz,s.state()["tip"]["pos"]) < 1e-10
            else:
                try:
                    freeze(s)
                except ValueError as exc:
                    assert "转轴" in str(exc)
                else:
                    raise AssertionError("双滑台错误进入了双转轴构型图")
                xyz = None
            result[name] = dict(kinds=kinds, passive=passive, cspace_axes=axes, world_xyz_m=xyz)
            if name == "Arm500_R2":
                assert axes == ["J1","J2"] and kinds == dict(J1="hinge", J2="hinge", J3="hinge",
                                                              jaw="slide", jaw_follower="slide")
                assert passive == ["jaw_follower"]
                result[name]["local_rank"] = space.local_mapping()["rank"]
                assert result[name]["local_rank"] == 2
                try:
                    s.set_target("jaw_follower", .003)
                except (ValueError, KeyError):
                    pass
                else:
                    raise AssertionError("被动夹指获得了独立驱动")
                s.set_target("jaw", .004)
                advance_steps(s, 250)
                jaw = s.joints()
                readings = [jaw[n]["value"] for n in ("jaw","jaw_follower")]
                assert abs(readings[0] - .004) < .001 and abs(readings[0]-readings[1]) < .0005, readings
                result[name]["master_follower_m"] = readings
            elif name == "pose_stage":
                assert axes == ["yaw", "pitch"] and not passive
                assert list(kinds.values()).count("slide") == 3 and list(kinds.values()).count("hinge") == 4
                try:
                    space.local_mapping()
                except ValueError as exc:
                    assert "不平行" in str(exc)
                    result[name]["planar_mapping"] = "nonparallel"
                else:
                    raise AssertionError("两根不平行转轴错误获得了固定平面局部逆映射")
            else:
                assert axes == [] and not passive and kinds == {"x":"slide","y":"slide"}
    return result


class Payload(HTMLParser):
    def __init__(self):
        super().__init__()
        self.inside = False
        self.data = ""

    def handle_starttag(self, tag, attrs):
        fields = dict(attrs)
        if tag == "script":
            assert "src" not in fields
            self.inside = fields.get("id") == "payload"
        if tag in ("link", "img"):
            assert not fields.get("href", fields.get("src", "")).startswith(("http:", "https:", "//"))

    def handle_endtag(self, tag):
        if tag == "script":
            self.inside = False

    def handle_data(self, data):
        if self.inside:
            self.data += data


def paths(app, out, count):
    from math import radians
    project = app/"examples/V2_J1_J2"
    output = out/f"双路线 {count}.json"
    table = output.with_suffix(".csv")
    html = output.with_suffix(".html")
    env = dict(os.environ, ARMSTUDIO_SETTINGS_DIR=str(out/"设置"))
    cmd = [sys.executable,"-B","-X","utf8",app/"main.py",project,"--cspace","--compare-paths",
           "--start-deg","-35","80","--end-deg","55","80","--samples",str(count),"--output",output,"--csv",table]
    run = subprocess.run(cmd, cwd=out, env=env, capture_output=True, timeout=870)
    assert run.returncode == 0 and not run.stdout, run.stderr[-3000:]
    report = json.loads(output.read_bytes())
    for n in ("joint","cartesian"):
        route = report[n]
        assert route["complete"] and route["reached_q"] and route["ok"] and len(route["samples"]) == count
        assert dist(route["samples"][0]["q"],[radians(-35),radians(80)]) < 1e-10
    with table.open(encoding="utf-8-sig",newline="") as stream:
        nrows = 0
        for row in csv.DictReader(stream):
            name = row["route"]
            i = int(row["index"])
            assert (name, i) == (("joint" if nrows < count else "cartesian"), nrows % count)
            sample = report[name]["samples"][i]
            assert float(row["u"]) == sample["u"] and [float(row[k]) for k in ("J1_rad","J2_rad")] == sample["q"]
            assert [float(row[k]) for k in ("x_m","y_m","z_m")] == sample["xyz"]
            assert bool(int(row["blocked"])) == sample["blocked"]
            nrows += 1
        assert nrows == 2*count
    # -S removes the guest venv's site-packages. Generating the HTML must need only the standard library.
    proc = subprocess.run([sys.executable,"-S","-B","-X","utf8",app/"tools/compute_console.py",
                           "chart",output,"--output",html], cwd=out, env=env, capture_output=True, timeout=150)
    assert proc.returncode == 0 and html.exists(), proc.stderr
    parser = Payload()
    data = html.read_bytes()
    parser.feed(data.decode("utf8"))
    payload = json.loads(parser.data)
    assert payload["names"] == ["J1","J2"] and len(payload["routes"]) == 2
    for name,embedded in zip(("joint","cartesian"),payload["routes"]):
        rows = embedded["samples"]
        assert len(rows) == count
        for src,row in zip(report[name]["samples"],rows):
            assert row == [src["u"],*map(degrees,src["q"]),*(v*1000 for v in src["xyz"]),src["blocked"]]
    gap = 1000 * dist(report["joint"]["samples"][count//2]["xyz"], report["cartesian"]["samples"][count//2]["xyz"])
    assert gap > 100
    return dict(count_per_route=count, equivalent_csv_rows=nrows, html_bytes=len(data),
                html_sha256=sha256(data).hexdigest(), json_bytes=output.stat().st_size,
                csv_bytes=table.stat().st_size, verified_embedded_rows=nrows, midpoint_gap_mm=gap)


def tape(app,out):
    dest = out/"虚拟手柄轨迹.jsonl"
    proc = subprocess.run([sys.executable,"-B","-X","utf8",app/"tools/compute_console.py","tape",
                           "--project",app/"examples/V2_J1_J2","--trace",dest],
                          cwd=out, capture_output=True, timeout=240)
    assert proc.returncode == 0, proc.stderr
    result = json.loads(proc.stdout)
    rows = [json.loads(s) for s in dest.read_bytes().splitlines()]
    samples = [r for r in rows if r["event"] == "sample"]
    assert result["outcome"] == "end_of_tape" and result["take_source"]["kind"] == "keyboard"
    assert rows[-1]["event"] == "end" and result["phase_steps"]["active"] > 0
    assert result["input_frames_applied"] == result["take_frames"]
    assert len(samples) == result["steps"]+1
    assert all(isclose(a["time_s"]+result["dt_s"], b["time_s"], abs_tol=1e-10) for a,b in zip(samples,samples[1:]))
    for n,sign in (("J1",1),("J2",-1)):
        assert (result["final"]["joints"][n]["feedback"]-result["start"]["joints"][n]["feedback"])*sign > .01
    return dict(source=result["take_source"], steps=result["steps"], applied_frames=result["input_frames_applied"],
                active_steps=result["phase_steps"]["active"], final=result["final"], outcome=result["outcome"])


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("app", type=Path)
    p.add_argument("out", type=Path)
    p.add_argument("--models-only", action="store_true")
    args = p.parse_args()
    app, out = args.app.resolve(), args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    data = {"models":models(app)}
    if not args.models_only:
        data.update(tape=tape(app,out), large_compare=paths(app,out,10001), short_compare=paths(app,out,31))
    print(json.dumps(data,ensure_ascii=True,allow_nan=False))
