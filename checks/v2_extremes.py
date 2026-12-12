"""Stress V2 reversal, soft stops, slow loaded motion, speed controls and rollback."""
import argparse
from hashlib import sha256
import json
from math import degrees, isfinite, log10, radians
import os
from pathlib import Path
import random
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

import mujoco as mj
import numpy as np

APP = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app", type=Path, default=APP, help="可选，独立的安装或源码根目录")
    parser.add_argument("--baseline", action="store_true", help="比较修订前的完整传动版本")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    APP = args.app.resolve()
sys.path.insert(0, str(APP))
from studio.control import Session
from studio.example_workspace import ensure_example_workspace
from studio.motion_replay import _pack
from studio.project import Project
from studio.transmission import approach
from studio.v2_layout import Layout, inspect_layout, save_variant


AXES = ("J1", "J2")
ENDS = {"J1": (-52, 118), "J2": (19, 160)}
SOURCE = APP/"examples/V2_J1_J2"
HEAVY = dict(speed_rad_s=radians(3600), acceleration_rad_s2=radians(36000),
             torque_nm=3., backlash_rad=0.)


def snapshot(path):
    return {p.relative_to(path): sha256(p.read_bytes()).hexdigest()
            for p in path.rglob("*") if p.is_file()}


def endpoints(arm, baseline):
    accepted, refused, overs = [], [], []
    for n in AXES:
        for ix, limit in enumerate(ENDS[n]):
            label = f"{n} {limit}°"
            try:
                arm.set_target(n, radians(limit))
            except ValueError:
                refused.append(label)
            else:
                accepted.append(label)
                assert arm.joints()[n]["target"] == arm.engine.model.jnt_range[AXES.index(n), ix]
            previous = arm.joints()[n]["target"]
            try:
                arm.set_target(n, radians(limit + (.000001 if ix else -.000001)))
            except ValueError:
                overs.append(label)
                assert previous == arm.joints()[n]["target"]
            else:
                raise AssertionError(label)
    if not baseline:
        assert len(accepted) == 4 and len(overs) == 4
        arm.schedule([(.1, {"J1": radians(-52), "J2": radians(19)}),
                      (.2, {"J1": radians(118), "J2": radians(160)})])
        arm.wait(.2)
        assert arm.joints()["J1"]["target"] == arm.engine.model.jnt_range[0, 1]
    arm.reset()
    return dict(nominal_accepted=accepted, nominal_refused=refused, outside_1e_6_deg_refused=len(overs))


def randomized():
    rng = random.Random(261212)
    count = 0
    over = excess_a = excess_v = 0.
    for dt in (.002, .05, .0002):
        for _ in range(130):
            a = radians(10**rng.uniform(-2, log10(36000)))
            v = radians(10**rng.uniform(-2, log10(3600)))
            profile = dict(acceleration_rad_s2=a, speed_rad_s=v)
            x, speed, goal = 0., 0., 1.
            for _ in range(2000):
                if rng.random() < .025:
                    goal = rng.choice((-1., 1., rng.uniform(-1, 1)))
                y, rate = approach(x, speed, goal, dt, profile)
                assert isfinite(y) and isfinite(rate)
                over = max(over, abs(y)-1)
                excess_a = max(excess_a, abs(rate-speed)/dt - a)
                excess_v = max(excess_v, abs(rate)-v)
                x, speed = y, rate
                count += 1
    assert max(over, excess_a, excess_v) < 1e-9
    return dict(seed=261212, command_steps=count, max_goal_roundoff_rad=over,
                excess_accel_rad_s2=excess_a, excess_velocity_rad_s=excess_v)


def trial(arm, kg, config, baseline):
    p = arm.transmission(dict(enabled=True, payload_kg=kg, J1=config, J2=config))
    d, m = arm.engine.data, arm.engine.model
    limits = np.array([[j["minimum"], j["maximum"]] for j in arm.joints().values()])
    rng = random.Random(260312)
    maximum = peak_v = peak_a = torque = servo_excess = 0.
    count = 0
    worst = None
    for step in range(9500):
        if step % 425 == 0:
            for axis, (lo, hi) in zip(AXES, limits):
                arm.set_target(axis, rng.choice((lo, hi, rng.uniform(lo, hi))))
        previous = d.userdata[2::3].copy()
        arm.step()
        assert np.isfinite(d.qpos).all() and np.isfinite(d.qvel).all()
        assert np.isfinite(d.userdata).all() and np.isfinite(d.ctrl).all()
        deviation = d.qpos - np.clip(d.qpos, *limits.T)
        if max(abs(deviation)) > maximum:
            maximum = float(max(abs(deviation)))
            idx = int(np.argmax(abs(deviation)))
            name = AXES[idx]
            worst = dict(axis=name, t=arm.clock, feedback_deg=degrees(d.qpos[idx]),
                         signed_excess_deg=degrees(deviation[idx]))
        if np.any(deviation):
            count += 1
        if not baseline and (step % 25 == 0 or np.any(deviation)):
            for i, (axis, row) in enumerate(arm.joints().items()):
                assert row["drive"]["limit_excess_rad"] == deviation[i]
                assert row["drive"]["tracking_error_rad"] == row["target"] - d.qpos[i]
        servo_excess = max(servo_excess, float(abs(d.ctrl - np.clip(d.ctrl,*limits.T)).max()))
        torque = max(torque, float(abs(d.qfrc_actuator).max()))
        peak_v = max(peak_v, float(abs(d.userdata[2::3]).max()))
        peak_a = max(peak_a, float(abs(d.userdata[2::3]-previous).max()/arm.dt))
    assert servo_excess < 1e-10 and not np.any(d.warning.number)
    assert torque <= p["J1"]["torque_nm"] + 1e-10
    assert peak_v <= p["J1"]["speed_rad_s"] + 1e-9
    assert peak_a <= p["J1"]["acceleration_rad_s2"] + 1e-9
    return dict(kg=kg, parameters=p["J1"], steps=step+1, seed=260312,
                physics_warnings=int(sum(d.warning.number)), peak_command_deg_s=degrees(peak_v),
                peak_command_deg_s2=degrees(peak_a), peak_torque_nm=torque, feedback_excess_steps=count,
                max_servo_excess_rad=servo_excess, worst_physical_excursion=worst)


def slow(arm):
    config = dict(speed_rad_s=radians(.1), acceleration_rad_s2=radians(.05),
                  backlash_rad=radians(10), torque_nm=.001)
    arm.transmission(dict(payload_kg=5., J1=config, J2=config))
    arm.set_target("J1", radians(55))
    home = arm.joints()["J1"]["value"]
    arm.wait(50.)
    before = arm.joints()["J1"]
    assert abs(before["value"] - home) < 1e-10 and before["drive"]["joint_effort"] == 0
    started = None
    for _ in range(1500):
        arm.step()
        if started is None and abs(arm.engine.data.ctrl[0] - home) > 1e-10:
            started = arm.clock
    after = arm.joints()["J1"]
    assert 50.99 < started < 51.01 and home < after["value"] < home+radians(.2)
    assert after["drive"]["peak_abs_effort"] <= .001
    return dict(kg=5, speed_deg_s=.1, acceleration_deg_s2=.05, backlash_deg=10,
                torque_nm=.001, first_servo_change_s=started, output_at_50s_deg=degrees(before["value"]),
                output_at_53s_deg=degrees(after["value"]), issued_deg=55.)


def desktop(folder, p, baseline, report):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
    from studio.recent_projects import RecentProjects
    from studio.ui import MainWindow
    from studio.workbench_transmission import TransmissionDialog
    app = W.QApplication.instance() or W.QApplication([])
    for font in ("msyh.ttc", "msyhbd.ttc"):
        G.QFontDatabase.addApplicationFont("C:/Windows/Fonts/"+font)
    app.setFont(G.QFont("Microsoft YaHei", 9))
    win = MainWindow(p, recent=RecentProjects(folder/"profile/recent.json"))
    win.physics_timer.stop()
    win.display_timer.stop()
    win.show()
    win.scripts.setCurrentIndex(0)
    traces, ticks = [], {}
    try:
        wall = 0.
        # Controlled event timestamps isolate speed conversion from Windows scheduling.
        with patch("studio.ui.monotonic", lambda: wall):
            for factor in (.25, .5, 1., 2.):
                win._transport("reset")
                win.findChild(G.QAction, "action_speed_" + str(int(100*factor))).trigger()
                assert win.live_speed == factor
                s = win.session
                s.set_target("J1", radians(55))
                s.set_target("J2", radians(60))
                win._transport("start")
                n = int(40/factor)
                for i in range(n):
                    if i == n//2:
                        s.set_target("J1", radians(25))
                    wall += .02
                    win._tick()
                win._transport("pause")
                assert abs(s.clock - .8) < 1e-10
                d = s.engine.data
                traces.append(np.concatenate((d.qpos, d.qvel, d.ctrl, d.userdata)))
                ticks[factor] = n
            for values in traces[1:]:
                np.testing.assert_array_equal(values, traces[0])
        # Also exercise the normal timer. Throughput can vary with local desktop load.
        measured = {}
        for factor in (.25, .5, 1., 2.):
            win._transport("reset")
            win.findChild(G.QAction, "action_speed_" + str(int(100*factor))).trigger()
            win.session.set_target("J1", radians(55))
            loop = C.QEventLoop()
            elapsed = C.QElapsedTimer()
            elapsed.start()
            win._transport("start")
            win.physics_timer.start()
            C.QTimer.singleShot(450, loop.quit)
            loop.exec()
            win.physics_timer.stop()
            wall_s = elapsed.elapsed()/1000
            win._transport("pause")
            measured[factor] = dict(wall_s=wall_s, sim_s=win.session.clock,
                                    ratio=win.session.clock/wall_s)
            assert win.session.clock > 0
        arm = win.session
        arm.transmission(dict(payload_kg=5., J1=HEAVY, J2=HEAVY))
        for n, j in arm.joints().items():
            arm.set_target(n, j["maximum"])
        for _ in range(1800):
            arm.step()
            if max(j["value"]-j["maximum"] for j in arm.joints().values()) > radians(.1):
                break
        arm.pause()
        before = snapshot(p.root)
        dlg = TransmissionDialog(win)
        dlg.show()
        app.processEvents()
        if not baseline:
            assert any("高于上限" in dlg.findChild(W.QLabel, n+"Overrun").text() for n in AXES)
            if report:
                assert dlg.grab().save(str(report.with_suffix(".png")))
        clock = arm.clock
        dlg.load.setValue(150.)
        with patch("studio.project.atomic_write", side_effect=PermissionError("模拟写入失败")):
            dlg.findChild(W.QPushButton, "applyTransmission").click()
        assert dlg.isVisible() and "模拟写入失败" in dlg.error.text()
        assert win.session is arm and arm.clock == clock and arm.transmission()["payload_kg"] == 5
        dlg.reject()
        assert snapshot(p.root) == before
        return dict(platform=app.platformName(), controlled_tick_ms=20, ticks=ticks, live_timer=measured,
                    physics_steps_each=400, final_arrays_identical=True, failed_save_rolled_back=True)
    finally:
        win.close()


def personal(folder, baseline, report):
    profile = folder/"个人设置"
    src = SOURCE/"project.json"
    original = snapshot(SOURCE)
    path = ensure_example_workspace(src, profile)
    assert path.is_relative_to(profile)
    p = Project.open(path)
    (p.root/p.data["scripts"][0]).write_text("print('个人编辑')", encoding="utf8")
    p.data["name"] = "个人双轴试转"
    p.save()
    mine = snapshot(p.root)
    assert path == ensure_example_workspace(src, profile) and mine == snapshot(p.root)
    fingerprints = {}
    for label, config in (("default", p.data["transmission"]),
                          ("old_direct", None),
                          ("custom", dict(enabled=True, payload_kg=.18,
                                          J1=dict(torque_nm=.7), J2=dict(torque_nm=.56)))):
        if config is None:
            p.data.pop("transmission", None)
        else:
            p.data["transmission"] = config
        p.save()
        with Session(p) as before:
            settings = before.transmission()
            fingerprints[label] = _pack(before.engine._recording_files)[0]
        unchanged = snapshot(p.root)
        reread = ensure_example_workspace(src, profile)
        with Session.load(reread) as reopened:
            assert settings == reopened.transmission()
            assert fingerprints[label] == _pack(reopened.engine._recording_files)[0]
            assert unchanged == snapshot(p.root)
    p = Project.open(path)
    p.data["transmission"] = Project.open(src).data["transmission"]
    p.save()
    # Restoring the key may change JSON key order, so check a fresh byte baseline.
    mine = snapshot(p.root)
    data = desktop(folder, p, baseline, report)
    if not baseline:
        from studio.example_workspace import copy_template
        copy = copy_template(p.root, folder/"边界示教")
        with Session(copy) as arm:
            log = arm.teach.start()
            expected = []
            for axis in AXES:
                for i, angle in enumerate(ENDS[axis]):
                    arm.set_target(axis, radians(angle))
                    expected.append(float(arm.engine.model.jnt_range[AXES.index(axis), i]))
                    arm.step()
            arm.teach.stop()
            rows = [json.loads(line) for line in log.read_bytes().splitlines()]
            targets = [r["value"] for r in rows if r["event"] == "target"]
            assert targets == expected
            data["teach_targets_at_xml_endpoints_rad"] = targets
    failed = folder/"中断试排"
    with patch("studio.v2_layout.store_xml", side_effect=PermissionError("模拟写入失败")):
        try:
            save_variant(p, Layout(320, (12., -110., 4.)), failed)
        except PermissionError:
            assert not failed.exists()
        else:
            raise AssertionError("试排失败仍生成了目标目录")
    lengths = []
    for length in (320, 290, 300):
        dest = folder/str(length)
        p = save_variant(p, Layout(length, (12., -110., 4.)), dest)
        p = Project.open(dest)
        assert inspect_layout(p).arm_mm == length
        with Session(p) as s:
            s.set_target("J1", radians(55))
            s.wait(.2)
            lengths.append((length, degrees(s.joints()["J1"]["value"])))
    assert snapshot(path.parent) == mine and snapshot(SOURCE) == original
    return dict(original_files=len(original), personal_files=len(mine), first_launch_preserved=True,
                model_archive_sha256=fingerprints,
                variant_rollback=True, reopened_response_deg=lengths, ui=data)


def run(baseline, report):
    with TemporaryDirectory(prefix="V2 极值 ") as d, Session.load(SOURCE) as arm:
        standard = arm.transmission()["J1"]
        return dict(mujoco=mj.__version__, baseline=baseline, timestep_s=arm.dt,
                    endpoints=endpoints(arm, baseline), randomized=randomized(),
                    reversal=[trial(arm, k, params, baseline) for k, params in
                              [(0, standard), (5, HEAVY), (0, HEAVY)]],
                    slow=slow(arm), personal=personal(Path(d), baseline, report))


if __name__ == "__main__":
    if args.report:
        args.report.parent.mkdir(exist_ok=True, parents=True)
    result = json.dumps(run(args.baseline, args.report), ensure_ascii=False, indent=2)
    if args.report:
        args.report.write_text(result+"\n", encoding="utf8")
    print(result)
