"""便携解释器、两个不同 cwd、冻结现场与双文件发布回滚的端到端命令行检查。"""
import argparse
import csv
from hashlib import sha256
import json
from math import cos, radians, sin
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(Path(__file__).resolve().parent)]


def prepare(folder):
    import mujoco as mj
    from studio.checkpoint import save
    from studio.control import Session
    from studio.cspace_route import encode
    from studio.example_workspace import copy_template
    from studio.scene import make_object

    p = copy_template(ROOT / "examples/V2_J1_J2", folder / "另一个 O'Brien & 裸臂")
    post = make_object("movable_post", "block")
    post.update(pos=[1., .8, .12], size=[.008, .008, .08])
    p.data["scene"].append(post)
    p.save()
    state = p.root / "checkpoints" / "冻结点.json"
    pair = folder / "冻结两点.armroute"
    multi = folder / "冻结三点.armroute"
    a, b = [radians(-35), radians(80)], [radians(55), radians(80)]
    with Session(p, render=False) as s:
        s.set_target("J1", .64)
        for _ in range(23):
            s.step()
        model, data = s.engine.model, s.engine.data
        addr = next(model.jnt_qposadr[i] for i,v in enumerate(model.jnt_type) if v == mj.mjtJoint.mjJNT_FREE)
        data.qpos[addr:addr+3] = [.30*cos(radians(10)), -.15+.30*sin(radians(10))+.244, .12]
        mj.mj_forward(model, data)
        save(s, state)
        pair.write_bytes(encode(s, ["J1","J2"], [a,b], 181))
        multi.write_bytes(encode(s, ["J1","J2"], [a, [.1,1.4], b], 181))
        clock = s.clock
        expected = s.compare_paths(a, b, samples=181)
        expected["snapshot_time_s"] = clock
        measured = [s.joints()[name]["value"] for name in ("J1", "J2")]
    return p, state, pair, multi, expected, measured


def check(folder, portable):
    from cspace_headless import BOOT
    src = portable / "runtime"
    if not (src / "python.exe").is_file() or not list(src.glob("python*._pth")):
        raise ValueError("--portable 请指向带隔离 runtime/python.exe 的 ArmStudio 便携目录")
    app = folder / "便携计算 副本"
    shutil.copytree(src, app / "runtime")
    shutil.copytree(ROOT / "studio", app / "studio", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    shutil.copytree(ROOT / "examples/V2_J1_J2", app / "examples/V2_J1_J2")
    shutil.copy2(ROOT / "main.py", app / "main.py")
    exe = app / "runtime/python.exe"
    guard = folder / "禁止图形.py"
    guard.write_text(BOOT, "utf8")
    events = folder / "图形调用"
    events.mkdir()
    dirs = [folder / "终端 A", folder / "目录 B & 输出"]
    for path in dirs:
        path.mkdir()
    env = {k:v for k,v in os.environ.items() if not k.upper().startswith(("PYTHON","QT_","ARMSTUDIO","MUJOCO_"))}
    env.update(ARMCHECK_APP=str(app), ARMCHECK_EVENTS=str(events))
    project, state, pair, multi, expected, measured = prepare(folder)
    entry = project.root / "project.json"
    original = {p:sha256(p.read_bytes()).hexdigest() for p in (entry, state, pair, multi)}

    def cli(*args, cwd=None, guarded=True, project_path=entry, ok=True, stdout=None, switch=True):
        cmd = [str(exe), "-B", "-X", "utf8", str(guard if guarded else app / "main.py")]
        if project_path is not None:
            cmd.append(str(project_path))
        if switch:
            cmd += ["--cspace", "--compare-paths"]
        cmd.extend(str(a) for a in args)
        child = subprocess.run(cmd, cwd=cwd or dirs[0], env=env, stdout=stdout or subprocess.PIPE,
                               stderr=subprocess.PIPE, timeout=75)
        assert (child.returncode == 0) == ok, (args, child.returncode, child.stderr.decode("utf8", "replace"))
        return child

    angles = ["--start-deg", "-35","80", "--end-deg", "55","80"]
    deg = [*angles, "--samples", "181"]
    first = json.loads(cli(*deg, guarded=False).stdout)
    second = json.loads(cli(*deg, cwd=dirs[1], project_path=project.root).stdout)
    assert first == second and first["joint"]["ok"] and first["cartesian"]["ok"]
    rawfile = dirs[0] / "重定向.json"
    with rawfile.open("wb") as dst:
        cli(*deg, cwd=dirs[1], stdout=dst)
    assert json.loads(rawfile.read_bytes()) == first
    # With no project/angles, the installed V2 uses its own frozen pose and demo end.
    default = json.loads(cli(project_path=None).stdout)
    assert default["names"] == ["J1","J2"] and len(default["joint"]["samples"]) == 81
    resumed = json.loads(cli("--from-checkpoint", state).stdout)
    assert resumed["start"] == measured and resumed["start"] != default["start"]
    capacity = cli(*angles, "--samples",10000)
    maximum = json.loads(capacity.stdout)
    assert len(maximum["joint"]["samples"]) == len(maximum["cartesian"]["samples"]) == 10000
    target, table = dirs[1] / "双路线.json", dirs[1] / "两种轨迹.csv"
    output = ["--output", target.name, "--csv", table.name]
    archived = cli(*deg, "--from-checkpoint", state.relative_to(project.root), *output, cwd=dirs[1])
    assert archived.stdout == b"" and json.loads(target.read_bytes()) == expected
    assert expected["snapshot_time_s"] != first["snapshot_time_s"]
    count = sum(row["blocked"] for row in expected["joint"]["samples"])
    assert count == 9 and expected["cartesian"]["ok"]
    with table.open(encoding="utf-8-sig", newline="") as f:
        csv_rows = list(csv.DictReader(f))
    assert len(csv_rows) == 362
    for r in csv_rows:
        route = expected[r["route"]]
        s = route["samples"][int(r["index"])]
        assert float(r["u"]) == s["u"] and [float(r[k]) for k in ("J1_rad","J2_rad")] == s["q"]
        assert [float(r[k]) for k in ("x_m","y_m","z_m")] == s["xyz"]
        assert bool(int(r["ok"])) == route["ok"] and bool(int(r["blocked"])) == s["blocked"]
    assert json.loads(cli("--route", pair).stdout) == expected
    rejected = cli("--route", multi, ok=False)
    assert b"" == rejected.stdout and "多段" in rejected.stderr.decode()
    old_json, old_csv = target.read_bytes(), table.read_bytes()
    assert cli(*deg, *output, cwd=dirs[1], ok=False).stdout == b""
    assert target.read_bytes() == old_json and table.read_bytes() == old_csv
    # Windows permits reading the old CSV but disallows replacing its directory entry.
    # The JSON was published first; on failing the second publication it must roll back.
    with table.open("rb"):
        locked = cli(*deg, *output, "--overwrite", cwd=dirs[1], ok=False)
        assert not locked.stdout and target.read_bytes() == old_json and table.read_bytes() == old_csv
        withheld = cli(*deg, "--csv", table.name, "--overwrite", cwd=dirs[1], ok=False)
        assert not withheld.stdout
    partial = cli("--start-deg","-51","150","--end-deg","117","150","--samples","2",
                  *output,"--overwrite",cwd=dirs[1])
    assert partial.stdout == b""
    data = json.loads(target.read_bytes())
    assert data["joint"]["complete"] and data["cartesian"]["failure"]["code"] == "joint_limit"
    with table.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 3 and rows[-1]["failure_code"] == "joint_limit" and rows[-1]["complete"] == "0"
    assert float(rows[-1]["failure_u"]) == data["cartesian"]["failure"]["u"]
    partial_bytes = target.read_bytes(), table.read_bytes()
    bad = cli("--samples",100001,*output,"--overwrite",cwd=dirs[1],ok=False)
    assert not bad.stdout and "100,000" in bad.stderr.decode()
    assert (target.read_bytes(), table.read_bytes()) == partial_bytes
    for flags in (["--grid",3,3], ["--start-deg",361,80], ["--from-checkpoint",state,"--output",state,"--overwrite"]):
        assert not cli(*flags, ok=False).stdout
    assert not cli("--compare-paths", switch=False, ok=False).stdout
    assert not list(dirs[1].glob(".armstudio-export-*"))
    assert all(sha256(p.read_bytes()).hexdigest() == digest for p,digest in original.items())
    logs = [json.loads(line) for path in events.glob("*.jsonl") for line in path.read_bytes().splitlines()]
    assert not [row for row in logs if row[0] == "forbidden"]
    engines = [row for row in logs if row[0] == "mujoco"]
    assert engines and all(row[1:] == ["disable","1"] for row in engines)
    version = next(row for row in logs if row[0] == "start")
    assert version[-1] == 1
    return dict(python_version=version[-2], isolated=True, qt_or_renderer_calls=0,
                runtime_sha256=sha256(exe.read_bytes()).hexdigest(), ordinary_portable_entry=True,
                cwd_count=len(dirs), external_project_unchanged=True, stdout_redirect_valid=True,
                checkpoint_time_s=expected["snapshot_time_s"], paired_route_equal=True,
                checkpoint_start_rad=measured, limit_samples_per_route=100000,
                checked_stdout_samples_per_route=len(maximum["joint"]["samples"]),
                maximum_stdout_bytes=len(capacity.stdout),
                rows_csv=len(csv_rows), joint_contacts=count, cartesian_contacts=0,
                partial_status=data["cartesian"]["failure"], partial_csv_rows=len(rows),
                unsupported_multi_route_rejected=True, output_pair_restored_on_second_failure=True,
                stdout_withheld_on_csv_failure=True, excess_budget_preserves_both_files=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--portable", type=Path, required=True, help="已解压的 Windows ArmStudio 便携目录")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="ArmStudio 便携双路线 ") as tmp:
        data = json.dumps(check(Path(tmp), args.portable.resolve()), ensure_ascii=False, indent=2)
    if args.report:
        args.report.write_text(data+"\n", "utf8")
    print(data)
