"""独立验证实际动力学试走，按需生成同一条路径空载通过、带载接触的个人对照工程。"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from math import degrees, dist, radians
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import mujoco as mj
import numpy as np

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
from studio.collision_planning import FrozenScene, plan
from studio.control import Session
from studio.example_workspace import copy_template
from studio.motion_trial import trial
from studio.planar_motion import DragScene, PlanarArm
from studio.scene import make_object
from studio.waypoints import Plan


SLOW = {"J1": {"speed": .25}}


def fixture(project, kg=1.5):
    """Modify a dedicated V2 copy in memory. Return Session.schedule points in SI."""
    post = make_object("trial_post", "obstacle")
    post.update(pos=[.336, .133, .07], size=[.012, .012, .14])
    project.data["scene"].append(post)
    project.data["transmission"] = dict(enabled=True, payload_kg=kg)
    return [(.8, dict(J1=radians(10), J2=radians(75)))]


def fixture_with_waypoints(project):
    points = fixture(project)
    with Session(project) as s:
        for title, cap in (("01 原速", {}), ("02 限速", SLOW)):
            path = project.root / "motions" / (title + ".waypoints.json")
            Plan(s.waypoint_model(), points, limits=cap).save(path)
            plan, _ = Plan.load(path, s.waypoint_model())
            assert plan.limits == cap and dict(points) == dict(plan.points)


def state(session):
    m, d = session.engine.model, session.engine.data
    flag = mj.mjtState.mjSTATE_INTEGRATION
    raw = np.empty(mj.mj_stateSize(m, flag))
    mj.mj_getState(m, d, raw, flag)
    files = {p.relative_to(session.project.root): sha256(p.read_bytes()).digest()
             for p in session.project.root.rglob("*") if p.is_file()}
    return (raw.tobytes(), session.clock, session.status, session.command_timestamp, session.joints(),
            session.sensors(), session.trajectory_active, files)


def run_trial(live, points, **options):
    before = state(live)
    with live.fork() as shadow:
        with ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(trial, shadow, points, **options).result(timeout=30)
    assert state(live) == before, "后台试走改变了原现场或工程文件"
    assert len(result.samples) <= options.get("max_samples", 600)
    if result.samples:
        assert result.samples[-1].step == result.steps
        assert all(b.time > a.time for a, b in zip(result.samples, result.samples[1:]))
        assert result.samples[0].time == 0.
    return result


def replay_direct(live, points, result):
    """Repeat through ordinary Session stepping, independently checking every returned frame."""
    live.schedule(points)
    live.start()
    contacts = []
    e = live.engine
    jac = np.empty((3, e.model.nv))
    assert len(result.samples) == result.steps+1
    for sample in result.samples:
        if sample.step:
            live.step()
        joints = live.joints()
        targets = {k: j["target"] for k,j in joints.items()}
        assert sample.targets == targets
        assert sample.feedback == {k:j["value"] for k,j in joints.items()}
        assert sample.velocity == {k:j["velocity"] for k,j in joints.items()}
        np.testing.assert_array_equal(sample.qpos, e.data.qpos)
        np.testing.assert_array_equal(sample.tip, e.data.site_xpos[e._tip])
        np.testing.assert_allclose(sample.target_tip, e.forward(targets)["pos"], atol=1e-10)
        mj.mj_jacSite(e.model, e.data, jac, None, e._tip)
        assert abs(np.linalg.norm(jac @ e.data.qvel) - sample.speed) < 1e-10
        if e.data.ncon:
            hit = min(live.contacts(), key=lambda h:h["distance"])
            assert {hit["a"],hit["b"]} == {"forearm_rail", "trial_post"}
            contacts.append((sample.step, hit))
    assert result.peak_speed == max(frame.speed for frame in result.samples)
    assert result.peak_tip_error == max(dist(frame.tip,frame.target_tip) for frame in result.samples)
    assert result.end_error == result.samples[-1].tip_error
    assert abs(result.command_end_error-result.samples[400].tip_error) < 1e-12
    if contacts:
        step, first = contacts[0]
        assert result.first_hit["step"] == step
        np.testing.assert_allclose(result.first_hit["pos"], first["point_world_m"])
    return len(contacts)


def compare_case(folder, kg):
    p = copy_template(APP/"examples/V2_J1_J2", folder/str(kg))
    points = fixture(p, kg)
    p.save()
    with Session.load(p.root) as s:
        targets = points[0][1]
        scene = FrozenScene(s)
        geometric = plan(scene, targets, search=False)
        assert geometric.code == "direct" and not geometric.hits
        goal = np.array(s.engine.forward(targets)["pos"])
        preview = DragScene(s, PlanarArm(s.engine)).preview(goal)
        assert preview.valid and not preview.contact
        result = run_trial(s, points)
        assert result.complete and not result.first_limit
        assert result.steps == 575 and abs(result.elapsed - 1.15) < 1e-10
        assert result.lag_s is not None and 0 < result.lag_s < .3
        if kg:
            assert not result.ok and result.code == "collision" and result.first_hit["step"] == 472
            assert result.first_hit["time"] > result.duration
            short = run_trial(s, points, settle_s=0)
            assert short.ok and short.command_end_error == short.end_error
            sparse = run_trial(s, points, max_samples=6)
            assert sparse.first_hit == result.first_hit
            assert {0,400,472,575} <= {f.step for f in sparse.samples}
            assert max(f.tip_error for f in sparse.samples) == result.peak_tip_error
            assert sparse.peak_speed == result.peak_speed and sparse.end_error == result.end_error
            partial = run_trial(s, points, max_steps=480, max_samples=6)
            assert not partial.ok and not partial.complete and partial.code == "budget"
            assert partial.first_hit == result.first_hit and partial.end_error is None
            slower = run_trial(s, points, limits=SLOW)
            assert slower.duration > 2 and slower.ok
        else:
            assert result.ok and result.first_hit is None
        contact_steps = replay_direct(s, points, result)
        return dict(payload_kg=kg, frozen=geometric.code, drag=preview.status,
                    target_xyz_m=goal.tolist(), code=result.code, steps=result.steps,
                    original_live_arrays_and_files_unchanged=True, sampled_frames_equal_to_execution=True,
                    first_hit=result.first_hit, contact_steps=contact_steps,
                    peak_tip_error_mm=result.peak_tip_error*1000, peak_speed_m_s=result.peak_speed,
                    half_chord_lag_ms=result.lag_s*1000, command_end_error_mm=result.command_end_error*1000,
                    residual_mm=result.end_error*1000, peak_error_rad=result.peak_joint_error,
                    retimed_duration_s=slower.duration if kg else None)


def edge_cases(folder):
    p = copy_template(APP/"examples/V2_J1_J2", folder/"预算与越程")
    points = [(.1, dict(J1=radians(118), J2=radians(160)))]
    with Session(p) as s:
        extreme = dict(speed_rad_s=radians(3600), acceleration_rad_s2=radians(36000),
                       torque_nm=3., backlash_rad=0.)
        s.transmission(dict(payload_kg=5., J1=extreme, J2=extreme))
        peak = run_trial(s, points, settle_s=2., max_samples=12)
        assert peak.complete and not peak.ok and peak.code == "limit"
        first = peak.first_limit
        assert first["joint"] == "J2" and first["excess"] > 0
        sample = next(frame for frame in peak.samples if frame.step == first["step"])
        assert sample.feedback["J2"] - s.joints()["J2"]["maximum"] == first["excess"]
        assert peak.peak_excess["J2"] >= first["excess"]
        s.set_target("J1", radians(65))
        s.wait(.072)
        s.pause()
        assert np.any(s.engine.data.qvel)
        count = 0
        def stop():
            nonlocal count
            count += 1
            return count > 17
        cancelled = run_trial(s, points, cancelled=stop, max_samples=6)
        assert cancelled.code == "cancelled" and 0 < cancelled.steps < 18
        assert not cancelled.complete and cancelled.end_error is None
        late = run_trial(s, points, timeout=1e-10)
        assert late.code == "budget" and late.end_error is None
        invalid = run_trial(s, [(.1, dict(J1=5.))])
        assert invalid.code == "error" and not invalid.ok
        with s.fork() as stalled:
            stalled.step = lambda: None
            stopped = trial(stalled, points)
            assert stopped.code == "error" and not stopped.complete and not stopped.steps
        with s.fork() as short:
            step = short.step
            def interrupted():
                step()
                short._motion = None
            short.step = interrupted
            early = trial(short, points)
            assert early.code == "error" and early.steps == 1 and not early.complete
            assert early.command_end_error is early.end_error is None
        nonzero = run_trial(s, [(.25, dict(J1=radians(40))), (.55, dict(J2=radians(75)))])
        assert nonzero.complete and nonzero.samples[0].qpos == list(s.engine.data.qpos)
        assert nonzero.samples[0].targets["J1"] == radians(65)
        assert nonzero.samples[0].velocity["J1"] == s.joints()["J1"]["velocity"]
    with Session.load(APP/"examples/bench") as bench:
        bench.wait(.1)
        bench.pause()
        assert bench.contacts()
        still = run_trial(bench, [(.07, {"elbow":bench.joints()["elbow"]["target"]})])
        assert still.ok and still.lag_s is None, still.message
    with Session.load(APP/"examples/Arm500_R2") as r2:
        jaw = run_trial(r2, [(.1, dict(jaw=r2.joints()["jaw"]["minimum"]))])
        assert jaw.complete and jaw.first_limit["excess"] < 0
        assert "jaw_follower" in jaw.samples[-1].feedback and "jaw_follower" not in jaw.samples[-1].targets
    return dict(first_limit=first, peak_j2_deg=degrees(peak.peak_excess["J2"]),
                cancelled_at_step=cancelled.steps, timeout=late.code, invalid=invalid.code,
                clock_stall=stopped.code, interrupted_schedule=early.code,
                captured_nonzero_velocity=True, existing_table_cube_contact_ignored=True,
                passive_feedback=True, jaw_first_signed_excess_m=jaw.first_limit["excess"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--fixture", type=Path, help="选填，生成 1.5 kg 的个人副本，须用空目录")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="独立试走 ") as temp:
        root = Path(temp)
        data = dict(mujoco=mj.__version__, dt_s=.002, schedule_s=.8, settle_s=.35,
                    empty=compare_case(root,0.), loaded=compare_case(root,1.5), checks=edge_cases(root))
    if args.fixture:
        copy_template(APP/"examples/V2_J1_J2", args.fixture, prepare=fixture_with_waypoints)
    result = json.dumps(data, ensure_ascii=False, indent=2)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(result+"\n", encoding="utf8")
    print(result)
