"""在只有 NumPy、mujoco-core 的 Python 环境实际启动计算入口。"""
import argparse
from importlib import metadata, util
import json
from math import cos, dist, isclose, sin
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]


def run(args, env, stdin=""):
    completed = subprocess.run(
        [sys.executable, "-B", "-X", "utf8", *map(str, args)], cwd=ROOT, env=env,
        input=stdin, capture_output=True, encoding="utf-8", timeout=60,
    )
    if completed.returncode:
        raise RuntimeError(f"{args} 返回 {completed.returncode}\n{completed.stdout}\n{completed.stderr}")
    return completed.stdout


def script_result(stdout):
    return json.loads(next(line.split("RESULT=", 1)[1] for line in stdout.splitlines() if "RESULT=" in line))


def check(folder):
    env = dict(os.environ, PYTHONNOUSERSITE="1", ARMSTUDIO_SETTINGS_DIR=str(folder / "设置"))
    for key in ("PYTHONPATH", "PYTHONHOME", "DISPLAY", "WAYLAND_DISPLAY", "MUJOCO_GL", "ARMSTUDIO_NO_RENDER"):
        env.pop(key, None)
    distributions = {d.metadata["Name"].lower(): d.version for d in metadata.distributions()}
    required = {"mujoco-core": "4.1.0", "numpy": "2.5.5"}
    assert all(distributions.get(k) == v for k, v in required.items()), distributions
    absent = ["PySide6", "glfw", "OpenGL", "cv2", "serial", "OCP"]
    assert "mujoco" not in distributions and all(util.find_spec(n) is None for n in absent), (
        "请在新建的虚拟环境中只安装 tools/requirements-headless.txt")
    v2 = folder / "V2 教学"
    v1 = folder / "V1 路点"
    for name, dest in (("V2_J1_J2", v2), ("V1_B125", v1)):
        shutil.copytree(ROOT / "examples" / name, dest, ignore=shutil.ignore_patterns("runs", "__pycache__"))

    line = json.loads(run(["main.py", v2, "--cspace", "--start-deg", 30, 95,
                           "--end-deg", 55, 95, "--samples", 11], env))
    samples = line["line"]["samples"]
    assert line["names"] == ["J1", "J2"] and len(samples) == 11
    errors = []
    for sample in samples:
        a, b = sample["q"]
        expected = [.30*cos(a) + .25*cos(a+b), -.15 + .30*sin(a) + .25*sin(a+b), .12]
        errors.append(dist(expected, sample["xyz"]))
    assert max(errors) < 1e-8, errors

    target = {"J1": .7, "J2": 1.5}
    requests = [{"op": "describe"}, {"op": "step", "count": 100, "target_rad": target},
                {"op": "step", "count": -1}, {"op": "observe"}, {"op": "reset"}]
    stdin = "".join(json.dumps(dict(req, id=i))+"\n" for i, req in enumerate(requests))
    replies = [json.loads(s) for s in run(["-m", "studio.headless_stream", v2], env, stdin).splitlines()]
    assert [r["id"] for r in replies] == list(range(len(requests)))
    assert [r["ok"] for r in replies] == [True, True, False, True, True]
    step = replies[1]["result"]
    assert step == replies[3]["result"] and step["step_index"] == 100
    assert isclose(step["time_s"], .2) and replies[4]["result"]["step_index"] == 0
    assert step["target_rad"] == target and step["q_rad"] != target
    assert dist(replies[4]["result"]["tip_world_m"], samples[0]["xyz"]) < 1e-8
    api = json.loads(run(["-c", (
        "import json, sys\n"
        "from studio.headless import open_project, advance_steps, snapshot\n"
        "with open_project(sys.argv[1]) as arm:\n"
        "    arm.set_target('J1', .7)\n"
        "    arm.set_target('J2', 1.5)\n"
        "    advance_steps(arm, 100)\n"
        "    print(json.dumps(snapshot(arm)))\n"
    ), v2], env))
    assert api["joints_rad"] == step["q_rad"] and api["tip_world_m"] == step["tip_world_m"]

    trial = folder / "双轴试走.jsonl"
    end = json.loads(run(["-m", "studio.waypoint_run", v1, "motions/关节往返.waypoints.json",
                          "--output", trial], env))
    with trial.open(encoding="utf-8") as f:
        start = json.loads(next(f))
        assert start["joint_units"] == {"J1": "rad", "J2": "rad"}
        first_hit = end["first_robot_contact"]
        assert first_hit and set(first_hit["pair"]) == {"marker", "palm"}
        for index in range(end["samples"]):
            sample = json.loads(next(f))
            assert sample["step"] == index and sample["event"] == "sample"
            if index == first_hit["step"]:
                assert any({c["a"], c["b"]} == set(first_hit["pair"]) for c in sample["contacts"])
        assert json.loads(next(f)) == end and not f.read()
    assert end["complete"] and end["code"] == "collision" and end["samples"] == end["steps"] + 1

    script = v2 / "scripts" / "输入后试走.py"
    script.write_text(
        'import json, sys\n'
        'label = input()\n'
        'angle = float(input())\n'
        'assert sys.stdin.readline() == ""\n'
        'arm.set_target("J1", angle)\n'
        'arm.set_target("J2", 1.5)\n'
        'arm.wait(.2)\n'
        'print("RESULT=" + json.dumps([label, arm.joints()["J1"]["value"], arm.pose()["pos"]]))\n',
        encoding="utf-8",
    )
    script_args = ["main.py", v2, "--script", script.relative_to(v2), "--no-render"]
    ordinary, recorded = (run([*script_args, *extra], env, "输入测试\n0.7\n")
                          for extra in ([], ["--record"]))
    result_plain = script_result(ordinary)
    assert result_plain == script_result(recorded) and result_plain[0] == "输入测试"
    assert isclose(result_plain[1], step["q_rad"]["J1"], abs_tol=1e-10)
    assert dist(result_plain[2], step["tip_world_m"]) < 1e-10
    record_path = Path(next(s.removeprefix("RUN_RECORD=") for s in recorded.splitlines() if s.startswith("RUN_RECORD=")))
    with record_path.open(encoding="utf-8") as f:
        versions = json.loads(next(f))["runtime"]
    assert versions["mujoco"] == required["mujoco-core"] and versions["numpy"] == required["numpy"]
    return {"platform": platform.system(), "architecture": platform.machine(), "python": platform.python_version(),
            "distributions": distributions, "missing_optional_modules": absent,
            "v2_fk_samples": len(samples), "max_fk_error_m": max(errors),
            "stdio_after_100_steps": step, "stdio_reject_then_observe_unchanged": True,
            "public_api_matches_stdio": True,
            "v1_trial_samples": end["samples"], "v1_first_contact": first_hit,
            "script_native_and_recorded": result_plain, "recorded_engine_version": versions["mujoco"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="ArmStudio compute ") as tmp:
        report = check(Path(tmp))
    text = json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2) + "\n"
    if args.report:
        args.report.write_text(text, encoding="utf-8")
    print(text, end="")


if __name__ == "__main__":
    main()
