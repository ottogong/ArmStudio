"""Exercise the measurement layout against synthetic, isolated J1 and J2 replies."""
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import serial
from d2f_history import run
from hardware_gui import PRESETS, ROOT, MainWindow, Project, RecentProjects, spin
from PySide6 import QtGui as G
from PySide6 import QtWidgets as W

from studio.hardware.catalog import DRIVERS, Registration
from studio.hardware.d2f import D2FDriver
from studio.hardware.d2f_model import ACTION, ELBOW_ACTION, ELBOW_ID, ID
from studio.hardware.d2f_protocol import GOALS


class Fake(D2FDriver):
    def __init__(self, port, firmware):
        super().__init__(port, elbow=firmware in ("D2F4", "D2F5", "D2F6"))
        self.version = firmware

    def connect(self):
        self._elbow_sign = 0
        self.data = {
            "firmware": self.version,
            "mode": "NONE", "phase": "IDLE", "reason": "IDLE", "enabled": 0, "ready": 1, "sign": 0,
            "age_ms": 5, "seq": 100, "errors": 0, "retries": 0, "pins_ok": 1, "holding": False, "steps": 0,
            "j1": 45.00, "j2": 180.00, "delta": 0., "drift": 0., "released": None, "remaining_ms": 0,
        }
        return self.status()

    def status(self):
        return self.data.copy()

    def hold(self, cancel):
        self.data.update(holding=True, mode="LOCK", phase="HELD", reason="HELD", enabled=3,
                         unheld=.022, remaining_ms=110000)
        return self.status()

    def execute(self, action, params, cancel, progress):
        firmware = self.data["firmware"]
        mode = ("E" if self._elbow else "S")+str(params["angle"])
        for row in run(firmware, mode, GOALS[mode], 10):
            if row["event"] == "reply":
                self.data = dict(row["status"], holding=True, enabled=3, firmware=firmware, retries=1)
                if self._elbow:
                    # J6 raw decreases on this fixture. The first E5 establishes
                    # the sensor polarity at the turnaround, J5 remains fixed.
                    if self.data["sign"]:
                        self._elbow_sign = -1
                    travel = self.data["delta"]
                    self.data.update(j1=45., j2=180.-travel, sign=self._elbow_sign,
                                     delta=travel if self._elbow_sign else -travel)
                progress(self.status())
        return self.status()

    def release(self):
        self.data.update(holding=False, enabled=0, released=.022, remaining_ms=0)
        return self.status()

    def disconnect(self):
        pass


def exercise(tmp, picture, firmware):
    elbow = firmware in ("D2F4", "D2F5", "D2F6")
    key, action, joint = (ELBOW_ID, ELBOW_ACTION, "J2") if elbow else (ID, ACTION, "J1")
    angles = (5, 15, 45) if elbow else (15, 45, 90)
    tmp.mkdir()
    os.environ["ARMSTUDIO_SETTINGS_DIR"] = str(tmp/"settings")
    project = Project.open(ROOT/"examples/V2_J1_J2").save_as(tmp/"arm")
    window = MainWindow(project, recent=RecentProjects(tmp/"startup.json"))
    window.resize(1480, 880)
    window.show()
    window.workspace.select("layout")
    window.workspace.board.load(PRESETS["关节实测"])
    spin()
    hw = window.hardware
    manage, motion, chart = [window.workbenches[key] for key in ("hardware", "hardware_motion", "hardware_feedback")]
    chart.tabs.setCurrentIndex(1)
    manage.device.setCurrentIndex(manage.device.findData(key))
    motion.refresh()
    assert manage.device.currentData() == key and motion.action.currentData() == action
    assert hw.capabilities()["feedback_axis"] == joint
    assert not motion.buttons["start"].isEnabled() and hw.status()["state"] == "disconnected"
    manage.scan()
    manage.port.setCurrentIndex(1)
    manage.buttons["connect"].click()
    spin(lambda: hw.status()["state"] == "connected")
    manage.refresh()
    assert not hw.status()["enabled"] and "45.000" in manage.readout.text()
    with patch("studio.hardware_ui._ask", return_value=True):
        manage.buttons["enable"].click()
        motion.refresh()
        assert not motion.buttons["start"].isEnabled()
        motion.buttons["hold"].click()
        spin(lambda: hw.status()["state"] == "holding")
    motion.refresh()
    assert "0.022" in motion.readout.text()
    if elbow:
        assert motion.fields["angle"].count() == 4
        for i in (1, 2, 3):
            motion.fields["angle"].setCurrentIndex(i)
            motion.refresh()
            assert not motion.buttons["start"].isEnabled()
        motion.fields["angle"].setCurrentIndex(0)
        motion.refresh()
    assert motion.buttons["start"].isEnabled()
    with patch("studio.hardware_ui._ask", return_value=False):
        motion.buttons["start"].click()
    assert not hw.outcomes()
    for i, angle in enumerate(angles):
        motion.fields["angle"].setCurrentIndex(i)
        motion.refresh()
        label = "5.14°" if angle == 5 else f"{angle}°"
        assert label in motion.buttons["start"].text() and motion.buttons["start"].isEnabled()
        if elbow and angle == 45:
            period, budget = ("1.25 ms", 13) if firmware == "D2F4" else ("2.5 ms", 20)
            assert period in motion.limits.text() and "1400" in motion.limits.text()
            short = hw.status()
            short["telemetry"]["remaining_ms"] = 1000*budget-1
            with patch.object(hw, "status", return_value=short):
                motion.refresh()
                assert not motion.buttons["start"].isEnabled()
                assert motion.text("d2f_short").format(budget) in motion.limits.text()
            motion.refresh()
            assert motion.buttons["start"].isEnabled()
        with patch("studio.hardware_ui._ask", return_value=True):
            motion.buttons["start"].click()
        spin(lambda count=i+1: len(hw.outcomes()) == count)
        motion.refresh()
        last, params, data = hw.outcomes()[-1]
        assert last == action and params["angle"] == angle and data["sign"] == (-1 if elbow else 1)
        assert motion.outcomes.item(i, 1).text() == f'{data["peak"]:+.3f}'
        if elbow and angle == 5:
            motion.fields["angle"].setCurrentIndex(3)
            motion.refresh()
            assert motion.buttons["start"].isEnabled() == (firmware == "D2F6")
            if firmware == "D2F6":
                assert "90°" in motion.buttons["start"].text() and "2.5 ms" in motion.limits.text()
                short = hw.status()
                short["telemetry"]["remaining_ms"] = 35999
                with patch.object(hw, "status", return_value=short):
                    motion.refresh()
                    assert not motion.buttons["start"].isEnabled()
                    assert motion.text("d2f_short").format(36) in motion.limits.text()
    chart.history.click()
    chart.axis.setCurrentText(joint)
    chart.slider.setValue(chart.slider.maximum())
    manage.refresh()
    spin()
    assert chart.a and chart.curves.bounds and chart.a.frames[-1]["measured_deg"] == {joint: 90. if elbow else 0.}
    pose = chart.projection.pose(chart.a.frames[-1], "measured")
    assert pose["J1"] == 0 and pose["J2"] > 1.56
    if elbow:
        peaks = [f["measured_deg"]["J2"] for f in chart.a.frames if f["telemetry"]["phase"] == "WAIT_OUT"]
        assert [round(v, 2) for v in peaks] == [84.86, 74.99, 45.]
    if picture:
        assert window.grab().save(str(picture))
    chart.metric_box.setCurrentIndex(chart.metric_box.findData("sensor"))
    chart.axis.setCurrentText("J2")
    assert chart.curves.bounds and chart.curves.bounds[2] == (135. if elbow else 7000*360/16384)
    motion.buttons["release"].click()
    spin(lambda: hw.status()["state"] == "connected")
    motion.refresh()
    assert "0.022" in motion.readout.text() and not motion.buttons["start"].isEnabled()
    assert window.close()
    print("PASS", firmware, joint, "layout, read-only connection, cancelled prompt, presets", angles,
          "and 90-degree availability, history, J6 and release")


if __name__ == "__main__":
    from studio.experiment_movie import _film_font
    app = W.QApplication([])
    app.setFont(G.QFont(_film_font(app), 9))
    with TemporaryDirectory() as folder, patch.object(serial, "Serial", side_effect=AssertionError) as opened:
        cases = ((ID, ACTION, "D2F3"), (ELBOW_ID, ELBOW_ACTION, "D2F6"),
                 (ELBOW_ID, ELBOW_ACTION, "D2F4"), (ELBOW_ID, ELBOW_ACTION, "D2F5"))
        for i, (key, action, firmware) in enumerate(cases, 1):
            spec = DRIVERS[key]
            assert action in spec.create("OFFLINE").presets() and spec.discover
            fake = Registration(spec.label, lambda port, v=firmware: Fake(port, v), lambda: ["OFFLINE"])
            with patch.dict(DRIVERS, {key: fake}):
                exercise(Path(folder)/firmware, Path(sys.argv[i]) if len(sys.argv) > i else None, firmware)
        opened.assert_not_called()
