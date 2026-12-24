"""Offline integration checks for declarative motion, XYZ telemetry, previews and F5."""
import csv
from itertools import product
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from types import SimpleNamespace
from unittest.mock import patch
import numpy as np


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from studio.hardware.api import Robot, RobotEndpoint, mock_robot
from studio.hardware.catalog import DRIVERS
from studio.hardware.cartesian import AXES, VirtualCartesianRobot
from studio.hardware.contracts import DeviceError
from studio.hardware.descriptions import allowed, confirmations
from studio.hardware.feedback import Projection, Trace
from studio.hardware.feedback_io import load_trace, save_trace
from studio.hardware.preview import provider
from studio.hardware.profiles import load_profile, save_profile
from studio.hardware.service import HardwareService

ARGS = dict(x=40., y=20., z=10., feed=80.)


def descriptions():
    for name in ("mock", "cartesian", "xh09"):
        driver = DRIVERS[name].create("")
        caps = driver.capabilities()
        assert json.loads(json.dumps(caps, allow_nan=False)) == caps
        assert caps["id"] == name and list(caps["axes"]) == caps["joints"]
        assert caps["sensors"] and caps["preview"] and caps["state_fields"] and caps["errors"]
        assert set(driver.presets()) == set(caps["motion_modes"]) - {"hold"}
    # Compare the displayed combinations directly with the intact D2V15 validator.
    valid = invalid = 0
    for action, fields in driver.presets().items():
        mode = caps["motion_modes"][action]
        for values in product(*fields.values()):
            p = dict(zip(fields, values))
            for rule in confirmations(mode, p):
                p[rule["field"]] = True
            try:
                driver.validate(action, p, p.get("both", mode["hold"] == "fresh"))
            except ValueError:
                invalid += 1
                assert not allowed(mode, p), (action, p)
            else:
                valid += 1
                assert allowed(mode, p), (action, p)
    assert valid and invalid
    print("PASS D2V15 capabilities:", valid, "allowed,", invalid, "rejected")


def offline(folder):
    descriptions()
    driver = VirtualCartesianRobot(time_scale=0.)
    service = HardwareService(driver)
    try:
        caps = service.capabilities()
        assert caps["joints"] == list(AXES) and "hold" not in caps["actions"]
        caps["motion_modes"]["move_xyz"]["fields"]["x"]["maximum"] = 500.
        assert service.capabilities()["motion_modes"]["move_xyz"]["fields"]["x"]["maximum"] == 300.
        profile = service.motion_profile()
        profile["joints"]["X"]["planning"].update(max_mm_s=20., feedback_bias_mm=.25)
        path = folder/"stage.json"
        save_profile(path, profile)
        service.set_motion_profile(load_profile(path, "cartesian", AXES))
        with np.testing.assert_raises(ValueError):
            load_profile(path, "mock", ("J1", "J2"))
        model = provider(caps)
        p = dict(ARGS, confirmed=True)
        service.connect().result(timeout=3)
        with np.testing.assert_raises(DeviceError):
            service.start("move_xyz", p)
        service.enable(True)
        with np.testing.assert_raises(DeviceError):
            Robot(RobotEndpoint(service).request).execute("move_xyz", **p)
        for bad in (dict(x=True), dict(y=float("nan")), dict(y=-.1), dict(z=121),
                    dict(feed=0), dict(x=301), dict(unexpected=True), dict(confirmed=False)):
            with np.testing.assert_raises((DeviceError, ValueError)):
                service.start("move_xyz", p | bad)
        assert not driver.starts
        trace = model.synchronized(profile, "move_xyz", None, ARGS, service.status())
        assert trace.total_s == 3.75
        assert np.allclose(trace.speed[[0,-1]], 0) and np.allclose(trace.acceleration[[0,-1]], 0)
        assert np.allclose(trace.speed.max(axis=0), [20, 10, 5])
        assert np.allclose(trace.position[:, 0], 4 * trace.position[:, 2])
        job = service.start("move_xyz", p)
        profile["joints"]["X"]["planning"]["max_mm_s"] = 155
        service.set_motion_profile(profile)
        result = job.result(timeout=4)
        assert result["sample_time_s"] == trace.total_s and result["commanded_deg"] == {}
        assert service.joints()["X"]["measured_mm"] == 40
        history = Trace(service.records())
        samples = [f for f in history.frames if f["action"] == "move_xyz"][:101]
        assert np.allclose([list(f["commanded_mm"].values()) for f in samples], trace.position)
        assert np.isclose(samples[25]["error_mm"]["X"], .25)
        # A scene can only accept these axes if it really has slide joints in metres.
        projection = object.__new__(Projection)
        projection.reference = dict.fromkeys(AXES, 0.)
        projection.engine = SimpleNamespace(_coupling={}, _joints={
            n: SimpleNamespace(kind="slide", minimum=0., maximum=1.) for n in AXES})
        assert projection.pose(samples[-1], "commanded") == dict(X=.04, Y=.02, Z=.01)
        projection.engine._joints["Z"].kind = "hinge"
        assert not projection.pose(samples[-1], "commanded")
        assert max(x or 0 for x in history.values("commanded", "X", "velocity")) <= 20
        dest = folder/"history.jsonl"
        save_trace(dest, history)
        assert load_trace(dest).frames == history.frames
        save_trace(dest.with_suffix(".csv"), history)
        with dest.with_suffix(".csv").open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.DictReader(stream))
            assert any(r["position_unit"] == "mm" and r["commanded_mm"] and not r["commanded_deg"] for r in rows)
        service.release().result(timeout=3)
        park = model.synchronized(profile, "park", None, {"feed": 80}, service.status())
        assert park.total_s > 0 and list(park.position[0]) == [40, 20, 10]
        driver.time_scale = 1.
        service.enable(True)
        job = service.start("park", dict(feed=10, confirmed=True))
        service.stop().result(timeout=3)
        with np.testing.assert_raises(DeviceError):
            job.result(timeout=3)
        assert not service.status()["enabled"]
        service.disconnect().result(timeout=3)
        assert not service.status()["commanded_mm"]
    finally:
        service.close()
    with mock_robot(VirtualCartesianRobot(time_scale=0.)) as robot:
        robot.execute("move_xyz", **p)
        assert robot.wait()["commanded_mm"]["Y"] == 20
        robot.execute("park", feed=100, confirmed=True)
        assert not any(robot.wait()["commanded_mm"].values())
    print("PASS virtual XYZ limits, authorization, snapshots, speed, feedback, logs, stop, Python")


def gui(folder):
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    os.environ["ARMSTUDIO_SETTINGS_DIR"] = str(folder/"settings")
    from PySide6 import QtWidgets as W
    from studio.project import Project
    from studio.recent_projects import RecentProjects
    from studio.region_layout import PRESETS
    from studio.ui import MainWindow

    def spin(condition=lambda: True):
        end = monotonic()+25
        while True:
            app.processEvents()
            if condition():
                return
            assert monotonic() < end, "timeout"
            sleep(.01)

    app = W.QApplication.instance() or W.QApplication([])
    project = Project.open(ROOT/"examples/V2_J1_J2").save_as(folder/"arm")
    main = MainWindow(project, recent=RecentProjects(folder/"startup.json"))
    try:
        main.show()
        main.workspace.select("layout")
        main.workspace.board.load(PRESETS["实机控制"])
        spin()
        service = main.hardware
        manage = main.workbenches["hardware"]
        motion = main.workbenches["hardware_motion"]
        manage.device.setCurrentIndex(manage.device.findData("cartesian"))
        manage.buttons["connect"].click()
        spin(lambda: service.status()["state"] == "connected")
        manage.refresh()
        manage.buttons["enable"].click()
        motion.refresh()
        assert set(motion.fields) == set(ARGS) and motion.buttons["hold"].isHidden()
        motion.fields["x"].setValue(55.)
        profile = main.show_tool("hardware_profile", floating=True)
        profile.fields["max_mm_s"].setValue(44.)
        profile.tabs.setCurrentIndex(1)
        profile.preview_fields["x"].setValue(55.)
        assert profile.trace.names == AXES and profile.trace.position[-1, 0] == 55
        duration = profile.trace.total_s
        profile.set_language("en")
        profile.set_theme("dark")
        motion.set_language("en")
        motion.set_theme("dark")
        assert motion.fields["x"].value() == 55.
        motion.buttons["start"].click()
        spin(lambda: service.status()["telemetry"].get("reason") == "DONE")
        assert service.status()["sample_time_s"] == duration
        feedback = main.show_tool("hardware_feedback", floating=True)
        feedback.set_theme("dark")
        feedback.set_language("en")
        feedback.history.click()
        feedback.tabs.setCurrentIndex(1)
        feedback.axis.setCurrentText("X")
        for metric in ("angle", "velocity", "acceleration", "error", "xy"):
            feedback.metric_box.setCurrentIndex(feedback.metric_box.findData(metric))
            spin()
            assert feedback.curves.bounds and "mm" in feedback.metric_box.currentText()
        feedback.slider.setValue(25)
        assert not feedback.projection.pose(feedback.a.frames[25], "measured")
        assert "mm" in feedback.table.item(0, 0).text()
        feedback.live.click()
        feedback.record.click()
        feedback.record.click()
        assert feedback.a.frames[0]["metadata"]["source"] == "feedback"
        editor = main.show_tool("editor", floating=True)
        entry = project.root/"scripts"/"stage.py"
        entry.parent.mkdir(exist_ok=True)
        entry.write_bytes((ROOT/"tools/robot_cartesian.py").read_bytes())
        editor.open_path(entry)
        editor.project_sources.pin_current()
        manager = main.workbenches["hardware"]
        manager.refresh()
        with patch("studio.hardware_ui._ask", return_value=True):
            manager.buttons["script"].click()
            spin(lambda: not main.runner.active)
        assert main.runner.last_result == "脚本完成", main.runner.last_failure
        assert service._driver.starts == 3 and not service.status()["enabled"]
        print("PASS Qt", app.devicePixelRatio(), "XYZ form, configuration, preview, feedback and F5")
    finally:
        main.close()
        spin()


if __name__ == "__main__":
    with TemporaryDirectory() as temp:
        offline(Path(temp))
        if "--headless" not in sys.argv:
            with patch("serial.Serial", side_effect=AssertionError("no hardware allowed")):
                gui(Path(temp))
