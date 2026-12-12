"""完整位姿、真实动力学执行、关节限位、命令起点及冻结场景预检。"""
import argparse
from hashlib import sha256
import json
import math
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import xml.etree.ElementTree as ET

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from studio.collision_planning import FrozenScene
from studio.control import Session
from studio.pose_ik import solve_pose
from studio.project import Project


def separation(a, b):
    # Independent angle comparison, invariant to the quaternion sign.
    a, b = np.asarray(a, float), np.asarray(b, float)
    a, b = a/np.linalg.norm(a), b/np.linalg.norm(b)
    return 4*math.asin(min(1., min(np.linalg.norm(a-b), np.linalg.norm(a+b))/2))


def digest(s):
    d = s.engine.data
    return (s.clock, s.status, s.command_timestamp, s.trajectory_active,
            *(a.tobytes() for a in (d.qpos, d.qvel, d.ctrl, d.act, d.qacc_warmstart)))


def residual(result, xyz, quat):
    p = result["achieved"]
    np.testing.assert_allclose(result["error_m"], math.dist(p["pos"], xyz), atol=1e-13)
    np.testing.assert_allclose(result["error_rad"], separation(p["quat"], quat), atol=1e-12)


def stage(folder):
    project = Project.open(ROOT/"examples/pose_stage").save_as(folder/"空间教学台")
    records = []
    with Session(project) as s:
        xyz = s.pose()["pos"]
        for angle in (40, -40):
            a = math.radians(angle)/2
            quat = np.array([math.cos(a), 0., math.sin(a), 0.])
            before = digest(s)
            r = s.plan_pose(xyz, quat, 1.2, 1.e-5, .0002)
            equivalent = s.plan_pose(xyz, -17*quat, 1.2, 1.e-5, .0002)
            assert r["ok"] and r["path_checks"] > 2 and digest(s) == before, r
            np.testing.assert_allclose(list(r["targets"].values()), list(equivalent["targets"].values()), atol=1e-10)
            residual(r, xyz, quat)
            assert abs(r["targets"]["x"]) > .005   # an offset tip needs translation as it rotates
            s.trajectory(r["points"])
            s.wait(.35)
            p = s.pose()
            error_m = math.dist(xyz, p["pos"])
            error_rad = separation(quat, p["quat"])
            assert error_m < 6e-5 and error_rad < .00025, (error_m, error_rad)
            records.append(dict(goal_deg=angle, ik_m=r["error_m"], ik_rad=r["error_rad"],
                                feedback_m=error_m, feedback_rad=error_rad, path_checks=r["path_checks"]))
        initial = digest(s)
        f = FrozenScene(s)
        half = [0, 0, 0, 1]
        half_turn = solve_pose(f, xyz, half)
        antipode = solve_pose(f, xyz, [0, 0, 0, -1])
        assert half_turn["ok"] and half_turn["targets"] == antipode["targets"]
        failed = solve_pose(f, [0, 0, 2], [1, 0, 0, 0])
        assert not failed["ok"] and failed["error_m"] > 1. and not failed["targets"]
        residual(failed, [0, 0, 2], [1, 0, 0, 0])
        stop = solve_pose(f, xyz, half, cancelled=lambda: True)
        assert stop["code"] == "cancelled" and not stop["targets"] and digest(s) == initial
        for bad in ([0, 0, 0, 0], [0, np.inf, 1, 0], [1, 0, 0], [1, 0, 0, 0j]):
            try:
                s.plan_pose(xyz, bad)
            except ValueError:
                pass
            else:
                raise AssertionError(bad)
    script = project.root/"scripts/01_pose.py"
    proc = subprocess.run([sys.executable, ROOT/"main.py", project.root/"project.json",
                           "--script", script, "--record"], timeout=35, capture_output=True)
    assert proc.returncode == 0, proc.stderr[-1500:]
    log = next((project.root/"runs").glob("*.jsonl"))
    events = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    text = "\n".join(e.get("message", "") for e in events if isinstance(e.get("message"), str))
    assert "−40" in text or "-40" in text or b"-40" in proc.stdout
    return dict(fixed_goal_m=xyz, trials=records, half_turn_rad=separation(half, half_turn["achieved"]["quat"]),
                out_of_workspace_m=failed["error_m"], cancelled=True, spawn_script_exit=proc.returncode)


def negative_cases(folder):
    with Session.load(ROOT/"examples/V1_B125") as s:
        initial = digest(s)
        p = s.pose()
        # Rotate the actual tool's local X by 30 degrees from its existing world heading.
        import mujoco as mj
        quat = np.empty(4)
        mj.mju_mulQuat(quat, np.asarray(p["quat"]), np.array([math.cos(math.pi/12), math.sin(math.pi/12), 0, 0]))
        v1 = s.plan_pose(p["pos"], quat)
        residual(v1, p["pos"], quat)
        assert not v1["ok"] and not v1["targets"] and not v1["points"] and v1["path_checks"] == 0
        assert digest(s) == initial and abs(v1["error_rad"]-math.pi/6) < 1e-8 and v1["error_m"] < 1e-10
    p = Project.open(ROOT/"examples/pose_stage").save_as(folder/"障碍")
    p.data["scene"].append(dict(name="stopper", kind="obstacle", pos=[.068, -.006, .119],
                                euler=[0]*3, size=[.016]*3, mass=.1, friction=.5, rgba=[1, 0, 0, 1]))
    p.save()
    with Session(p) as s:
        start = digest(s)
        near = s.pose()
        behind = (np.array(near["pos"])+[.09, 0, 0]).tolist()
        raw = solve_pose(FrozenScene(s), behind, near["quat"])
        assert raw["ok"]
        blocked = s.plan_pose(behind, near["quat"])
        assert blocked["code"] == "blocked" and not blocked["points"] and not blocked["targets"] and digest(s) == start
        s.set_target("x", .09)
        command = digest(s)
        return_path = s.plan_pose(near["pos"], near["quat"])
        assert return_path["code"] == "blocked" and "伺服目标" in return_path["reason"] and digest(s) == command
    p = Project.create(folder/"无驱动")
    with Session(p) as s:
        tip = s.pose()
        hold = s.plan_pose(tip["pos"], tip["quat"])
        miss = s.plan_pose(tip["pos"], [0, 1, 0, 0])
        assert hold["ok"] and not hold["points"] and not miss["ok"] and not miss["targets"]
    return dict(b125_position_m=v1["error_m"], b125_angle_rad=v1["error_rad"], b125_reason=v1["reason"],
                measured_path=blocked["code"], command_interpolation=return_path["code"], unactuated_static_hold=True)


def coupled(folder):
    p = Project.open(ROOT/"examples/Arm500_R2").save_as(folder/"受限从指")
    path = p.root/p.data["robot"]
    tree = ET.parse(path)
    wrist = tree.find(".//body[@name='wrist']")
    site = wrist.find("site")
    wrist.remove(site)
    site.set("pos", "0 0 0")
    tree.find(".//body[@name='left']").append(site)
    tree.find(".//joint[@name='jaw_follower']").set("range", ".004 .008")
    tree.write(path, encoding="utf-8")
    with Session(p) as s:
        f = FrozenScene(s, ["jaw"])
        start = digest(s)
        cases = []
        for requested, ok in ((.0055, True), (.001, False)):
            goal = s.engine.forward({"jaw": requested})
            r = solve_pose(f, goal["pos"], goal["quat"], position_tolerance=.00001)
            residual(r, goal["pos"], goal["quat"])
            assert r["ok"] is ok, r
            if ok:
                assert set(r["targets"]) == {"jaw"} and abs(r["targets"]["jaw"]-requested) < 1e-5
                f.pose([r["targets"]["jaw"]])
                assert not f.exceeded_follower()
            else:
                assert not r["targets"] and r["error_m"] >= .00299
            cases.append({"master_request_m": requested, "ok": ok, "error_m": r["error_m"]})
        assert digest(s) == start
    return dict(follower_low_m=.004, cases=cases)


def passive(folder):
    p = Project.open(ROOT/"examples/pose_stage").save_as(folder/"自由滑轴")
    path = p.root/p.data["robot"]
    tree = ET.parse(path)
    tree.find("actuator").remove(tree.find(".//position[@joint='z']"))
    tree.find(".//body[@name='z_carriage']").set("gravcomp", "0")
    tree.write(path, encoding="utf-8")
    with Session(p) as s:
        s.wait(.3)
        z = s.joints()["z"]
        assert z["target"] is None and z["value"] < -.001, z
        goal = s.pose()
        before = digest(s)
        keep = s.plan_pose(goal["pos"], goal["quat"])
        assert keep["ok"] and "z" not in keep["targets"] and "z" not in keep["independent"], keep
        target = np.asarray(goal["pos"]) + [0, 0, .022]
        failure = s.plan_pose(target, goal["quat"])
        assert not failure["ok"] and not failure["points"] and digest(s) == before, failure
    return dict(passive_z_m=z["value"], commanded_axes=keep["independent"],
                fixed_orientation_raise_failed=True, error_m=failure["error_m"], error_rad=failure["error_rad"])


def public_kuka(folder):
    from urdf_import import kuka_project
    project, _, base, path, meshes = kuka_project(folder)
    with Session(project) as s:
        start = digest(s)
        q = dict(zip(s.joints(), (.35, -.58, .18, -.85, .35, .45, -.25), strict=True))
        f = FrozenScene(s)
        candidates, orientations = [], []
        for wrist in (-.25, .35):
            q[next(reversed(q))] = wrist
            reference = s.engine.forward(q)
            r = solve_pose(f, reference["pos"], reference["quat"], position_tolerance=1e-5, angle_tolerance=2e-4)
            assert r["ok"], r
            measured = s.engine.forward(r["targets"])
            assert math.dist(measured["pos"], reference["pos"]) < 1e-5 and separation(measured["quat"], reference["quat"]) < 2e-4
            orientations.append(reference)
            candidates.append(dict(ik_m=r["error_m"], ik_rad=r["error_rad"], evaluations=r["evaluations"]))
        assert math.dist(orientations[0]["pos"], orientations[1]["pos"]) < 1e-11
        assert abs(separation(orientations[0]["quat"], orientations[1]["quat"]) - .60) < 1e-10
        guarded = s.plan_pose(reference["pos"], reference["quat"])
        assert guarded["code"] == "start_collision" and not guarded["points"] and digest(s) == start
        f.pose(f.start)
        contact = f.contacts(f.data)[0]
    return dict(source=base+"model.urdf", urdf_sha256=sha256(path.read_bytes()).hexdigest(), meshes=len(meshes),
                trials=candidates, orientation_difference_rad=.60, preflight=guarded["code"],
                contact=contact["pair"], penetration_m=-contact["distance"], executed=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kuka", action="store_true", help="额外下载固定版本 KUKA iiwa 公开 URDF 与 16 个网格")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="全位姿逆解 ") as tmp:
        folder = Path(tmp)
        result = dict(stage=stage(folder), negative=negative_cases(folder), r2=coupled(folder), passive=passive(folder))
        if args.kuka:
            result["public_kuka"] = public_kuka(folder)
    report = json.dumps(result, ensure_ascii=False, indent=2)
    if args.report:
        args.report.write_text(report+"\n", encoding="utf-8")
    print(report)
