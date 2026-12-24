"""Verify clock separation, recording, historical adapters, and GUI-only MuJoCo layers."""
import argparse
import csv
import json
from math import isclose, radians
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from studio.board_feedback import BoardFeed
from studio.control import Session
from studio.encoder_pose import AxisCalibration, calibration_model
from studio.hardware.feedback import Observer, Projection, SOURCES, Trace, normalize
from studio.hardware.feedback_io import load_trace, save_trace
from studio.hardware.mock import MockRobotDriver
from studio.hardware.service import HardwareService
from studio.hardware.xh09_geometry import plan_line


def sample(i, **overrides):
    row = dict(event="sample", host_s=10 + i*.1, received_host_s=1+i*.05,
               state="running", connection_id="test", device_id="mock", is_mock=True, aligned=True,
               commanded_deg={"J1": i*i, "J2": 90.}, measured_deg={"J1": i*i+.25, "J2": 90.},
               simulation_deg={"J1": i}, sim_s=i*.2, pulses={"J1": i, "J2": 0})
    return dict(row, **overrides)


def offline(tmp):
    assert "PySide6" not in sys.modules
    trace = Trace(sample(i) for i in range(4))
    assert trace.values("measured", "J1", "error") == [.25]*4
    assert isclose(trace.values("commanded", "J1", "acceleration")[2], 800)
    assert isclose(trace.values("simulation", "J1", "velocity")[2], 5)
    for fields in ({"state": "fault"}, {"state": "disconnected"}, {"state": "stopping"},
                   {"connection_id": ""}, {"telemetry": {"reason": "STOP"}},
                   {"telemetry": {"reason": "TIMEOUT"}}, {"telemetry": {"reason": "EXPIRED"}}):
        row = normalize(sample(1, **fields))
        assert not row["commanded_deg"] and not row["measured_deg"] and not row["error_deg"]
    assert normalize(sample(1, aligned=False))["error_deg"] == {}
    assert normalize(sample(1, is_mock=False, device_id="xh09"))["measured_deg"] == {}
    for fields in ({"reset": 1}, {"connection_id": "two"}, {"sim_s": .01},
                   {"host_s": 12}, {"motion_id": "fresh"}, {"board_segment": 3}):
        rows = Trace([sample(0), sample(1), sample(2, **fields)])
        assert 2 in rows.breaks
        assert rows.values("commanded", "J1", "velocity")[2] is None
    with np.testing.assert_raises(ValueError):
        Trace([sample(1, commanded_deg={"J1": float("nan")})])
    with np.testing.assert_raises(ValueError):
        Trace([sample(1, pulses={"J1": -1})])
    with np.testing.assert_raises(ValueError):
        Trace([sample(1, host_s=False)])

    path = tmp / "反馈.jsonl"
    save_trace(path, trace)
    assert load_trace(path).frames == trace.frames
    with np.testing.assert_raises(ValueError):
        save_trace(path, trace)
    out = tmp / "导出.csv"
    save_trace(out, trace)
    with out.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
        assert len(rows) == 8 and rows[2]["measured_minus_commanded_deg"] == "0.25"
        assert isclose(float(rows[2]["commanded_deg_s2"]), 800)
    history = load_trace(ROOT / "assets/telemetry/encoder-observations.jsonl")
    assert len(history.frames) == 22 and sum(bool(f["measured_deg"]) for f in history.frames) == 21
    assert not any(f["error_deg"] for f in history.frames)

    plan = plan_line(10, 0)
    points = []
    for k, phase in ((0, "SETTLE"), (plan["leg_frames"], "LINE"), (plan["frames"], "DONE")):
        j1, j2 = plan["positions"][k]
        e1, e2 = plan["counts"][k]
        points.append(dict(t_s=k*.0025, index=k, phase=phase, j1=j1, j2=j2, edges1=e1, edges2=e2))
    record = dict(mode="line", firmware="D2V15", ticket="a", confirmed=True, start_deg=[0, 90],
                  angle_deg=0, distance_mm=10, samples=points, initial=dict(ticket="a"),
                  last=dict(phase="DONE", reason="DONE", ticket="a"))
    old = tmp / "line.jsonl"
    old.write_text(json.dumps(record)+"\n"+json.dumps(dict(record, confirmed=False)), encoding="utf8")
    line = load_trace(old)
    assert len(line.frames) == 6 and line.frames[1]["commanded_deg"]["J2"] < 90
    assert not any(f["measured_deg"] or f["error_deg"] for f in line.frames)
    assert all(not f["commanded_deg"] for f in line.frames[3:])
    points[1]["j1"] += 1
    old.write_text(json.dumps(record), encoding="utf8")
    with np.testing.assert_raises(ValueError):
        load_trace(old)
    print("无 Qt · 采样时钟、状态失效、记录、误差、旧直线回执、22 帧软件回环通过")
    return trace


def sensor(session):
    board = session.board_feed = BoardFeed("loop://")
    board.open()
    model = calibration_model(session.engine)
    axes = {"J1": AxisCalibration(0, 30, 1), "J2": AxisCalibration(0, 90, 1)}
    board.set_calibration(axes, model.limits, model_sha256=model.sha256, assembly="fixture")
    obs = Observer(HardwareService(), session)
    pose = Projection(session.engine)
    frame = dict(source="r2_mt6701", ms=30)
    angle = dict(deg=0, raw=0, ok=True, i2c_status=0)
    frame.update(J1=angle, J2=angle)

    def receive(ms):
        board.receive((json.dumps(dict(frame, ms=ms))+"\n").encode(), monotonic())
        return obs.snapshot()

    fresh = receive(30)
    np.testing.assert_allclose(list(fresh["measured_deg"].values()), [30, 90])
    assert pose.pose(fresh, "measured") and not fresh["error_deg"]
    assert not pose.pose(dict(fresh, model_sha256="other"), "measured")
    with patch("studio.board_feedback.monotonic", return_value=monotonic()+1):
        assert obs.snapshot()["measured_deg"] == {}
    frame["J2"] = dict(angle, ok=False, i2c_status=2)
    partial = receive(80)
    assert partial["measured_deg"].keys() == {"J1"} and not pose.pose(partial, "measured")
    assert 1 in Trace([partial, receive(2)]).breaks
    board.close()
    assert not obs.snapshot()["measured_deg"]
    session.board_feed = None


def exercise(app, session, trace, tmp):
    from PySide6 import QtWidgets as W
    from studio.hardware_feedback_ui import HardwareFeedbackDialog

    driver = MockRobotDriver(duration=.16)
    service = HardwareService(driver)
    before = session.engine.state(), session.sensors()
    q, ctrl = session.engine.data.qpos.copy(), session.engine.data.ctrl.copy()
    dialog = HardwareFeedbackDialog(service, session)
    try:
        dialog.show()
        app.processEvents()
        assert driver.opens == 0 and not dialog.view.image.isNull(), dialog.message.text()
        dialog.record.click()
        service.connect().result(3)
        service.enable(True)
        action = service.start("test_sweep", dict(degrees=15, confirmed=True))
        action.result(5)
        dialog.tick()
        dialog.record.click()
        assert len(dialog.a.frames) >= 2 and dialog.a.frames[-1]["aligned"]
        row = dialog.a.frames[-1]
        assert all(dialog.projection.pose(row, name) for name in SOURCES)
        np.testing.assert_allclose(dialog.projection.xy(row, "commanded"), (300, 100), atol=1e-6)
        # Distinct positions for all layers test the rendered difference, independent of text.
        row = dict(row, target_si={"J1": radians(57), "J2": radians(71)},
                   measured_deg={"J1": -10, "J2": 110})
        dialog.set_trace(Trace([row]), "四层")
        app.processEvents()
        drawn = dialog.view.image.copy()
        for source, toggle in dialog.layers.items():
            toggle.click()
            assert dialog.view.image != drawn, source
            toggle.click()
            assert dialog.view.image == drawn, source
        assert dialog.preview.data is not session.engine.data and not dialog.preview.data.ncon
        dialog.history.click()
        assert len(dialog.a.frames) >= 50
        dialog.slider.setValue(dialog.slider.maximum()//2)
        dialog.play.click()
        dialog.tick()
        dialog.pause()
        dialog.set_trace(trace, "第二次", secondary=True)
        assert dialog.b is trace
        for i in range(dialog.metric_box.count()):
            dialog.metric_box.setCurrentIndex(i)
            app.processEvents()
            assert dialog.curves.bounds is not None, dialog.metric_box.currentText()
            assert not dialog.grab().isNull()
        dialog.clear_b.click()
        assert dialog.b is None
        dialog.tabs.setCurrentIndex(2)
        assert "host_s" in dialog.details.toPlainText()
        with patch.object(W.QFileDialog, "getSaveFileName", return_value=(str(tmp/"a.jsonl"), "")):
            dialog.save.click()
        with patch.object(W.QFileDialog, "getOpenFileName", return_value=(str(tmp/"a.jsonl"), "")):
            dialog.open_a.click()
        assert dialog.a_name == "a.jsonl"
        dialog.tabs.setCurrentIndex(0)
        dialog.live.click()
        dialog.hide()
        assert dialog.preview.renderer is None and not dialog.timer.isActive()
        dialog.show()
        app.processEvents()
        assert driver.opens == driver.starts == 1
        assert service.status()["state"] == "connected"
        service.close()
        dialog.tick()
        assert not dialog.last_poses["commanded"] and not dialog.last_poses["measured"]
        dialog.history.click()
        assert not dialog.a.frames[-1]["commanded_deg"]
        assert (session.engine.state(), session.sensors()) == before
        assert np.array_equal(session.engine.data.qpos, q) and np.array_equal(session.engine.data.ctrl, ctrl)
        with Session.load(ROOT/"examples/bench") as other:
            dialog.rebind(other)
            dialog.tick()
            assert dialog.a is None and dialog.preview.engine is other.engine
            assert not dialog.projection.pose(row, "measured")
            dialog.close()
        print(f"Qt {dialog.devicePixelRatioF()*100:.0f}% · 四层图像、六种曲线、对照与回放、会话切换通过")
    finally:
        dialog.close()
        service.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--headless", action="store_true")
    args = parser.parse_args()
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    with TemporaryDirectory() as work, patch("serial.Serial", side_effect=AssertionError("不能连接实物")):
        tmp = Path(work)
        os.environ["ARMSTUDIO_SETTINGS_DIR"] = str(tmp/"settings")
        trace = offline(tmp)
        with Session.load(ROOT/"examples/V2_J1_J2") as session:
            sensor(session)
            assert "PySide6" not in sys.modules
            if not args.headless:
                from PySide6 import QtWidgets as W
                app = W.QApplication([])
                app.setQuitOnLastWindowClosed(False)
                exercise(app, session, trace, tmp)


if __name__ == "__main__":
    main()
