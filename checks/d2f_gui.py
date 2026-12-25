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

ELBOW_BOARDS = ("D2F4", "D2F5", "D2F6", "D2F7")


class Fake(D2FDriver):
    def __init__(self, port, firmware):
        super().__init__(port, elbow=firmware in ELBOW_BOARDS)
        self.version = firmware

    def connect(self):
        self._elbow_sign = 0
        self.data = {
            "firmware": self.version,
            "mode": "NONE", "phase": "IDLE", "reason": "IDLE", "enabled": 0, "ready": 1, "sign": 0,
            "age_ms": 5, "seq": 100, "errors": 0, "retries": 0, "pins_ok": 1, "holding": False, "steps": 0,
            "j1": 45.00, "j2": 180.00, "delta": 0., "drift": 0., "released": None, "remaining_ms": 0,
        }
        if self.version == "D2F7":
            self.seq = 100
            self.data.update(j2=None, j1_error=0, j2_error=-2, errors=1, delta=None, drift=None,
                             samples=[], sample_gap=False, ticket="00000000")
        return self.status()

    def status(self):
        return self.data.copy()

    def hold(self, cancel):
        self.data.update(holding=True, mode="LOCK", phase="HELD", reason="HELD", enabled=3,
                         unheld=.022, remaining_ms=110000)
        return self.status()

    def record(self, mode):
        # E45 starts without either encoder. J6 comes back on E15, J5 on E5.
        self.seq += 1
        travel = self.data["delta"]
        data = self.data
        data.update(sign=1, seq=self.seq, errors=2, ticket=f'{int(mode[1:]):08x}',
                    j1=45., j2=180.+travel, j1_error=0, j2_error=0, sample_gap=False)
        if mode in ("E45", "E15"):
            data.update(j1=None, j1_error=-1, drift=None)
        if mode == "E45":
            data.update(j2=None, j2_error=-2, peak=None, final=None, delta=None, unheld=None)
        capture = {k: data[k] for k in ("seq", "ticket", "mode", "phase", "steps", "delta", "drift")}
        capture.update(board_us=10000*self.seq, raw5=-1 if data["j1"] is None else 2048,
                       raw6=-2 if data["j2"] is None else round(data["j2"]*16384/360))
        data["samples"] = [capture]

    def execute(self, action, params, cancel, progress):
        firmware = self.data["firmware"]
        mode = ("E" if self._elbow else "S")+str(params["angle"])
        for row in run(firmware, mode, GOALS[mode], 10):
            if row["event"] == "reply":
                self.data = dict(row["status"], holding=True, enabled=3, firmware=firmware, retries=1)
                if firmware == "D2F7":
                    self.record(mode)
                elif self._elbow:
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
    elbow = firmware in ELBOW_BOARDS
    recording = firmware == "D2F7"
    key, action, joint = (ELBOW_ID, ELBOW_ACTION, "J2") if elbow else (ID, ACTION, "J1")
    choices = (5, 15, 45, 90) if elbow else (15, 45, 90)
    angles = (45, 15, 5) if recording else choices[:3]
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
            assert motion.buttons["start"].isEnabled() == recording
        motion.fields["angle"].setCurrentIndex(0)
        motion.refresh()
    assert motion.buttons["start"].isEnabled()
    with patch("studio.hardware_ui._ask", return_value=False):
        motion.buttons["start"].click()
    assert not hw.outcomes()
    for i, angle in enumerate(angles):
        index = choices.index(angle)
        motion.fields["angle"].setCurrentIndex(index)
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
        assert last == action and params["angle"] == angle and data["sign"] == (-1 if elbow and not recording else 1)
        if recording and angle == 45:
            assert all(motion.outcomes.item(index, j).text() == "—" for j in (1, 2, 3))
            assert not hw.status()["sensor_deg"] and not hw.status()["measured_deg"]
            assert hw.status()["pulses"] == {"J1": 0, "J2": 2800}
        else:
            assert motion.outcomes.item(index, 1).text() == f'{data["peak"]:+.3f}'
        if elbow and angle == 5:
            motion.fields["angle"].setCurrentIndex(3)
            motion.refresh()
            assert motion.buttons["start"].isEnabled() == (firmware in ("D2F6", "D2F7"))
            if firmware in ("D2F6", "D2F7"):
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
    if recording:
        peaks = [f for f in chart.a.frames if f["telemetry"]["phase"] == "WAIT_OUT"]
        assert len(peaks) == 3 and round(peaks[0]["commanded_deg"]["J2"], 6) == 45.
        assert not peaks[0]["measured_deg"] and not peaks[0]["sensor_deg"]
        assert [round(f["measured_deg"]["J2"], 2) for f in peaks[1:]] == [74.99, 84.86]
    elif elbow:
        peaks = [f["measured_deg"]["J2"] for f in chart.a.frames if f["telemetry"]["phase"] == "WAIT_OUT"]
        assert [round(v, 2) for v in peaks] == [84.86, 74.99, 45.]
    if picture:
        assert window.grab().save(str(picture))
    chart.metric_box.setCurrentIndex(chart.metric_box.findData("sensor"))
    chart.axis.setCurrentText("J2")
    raw_min = 180. if recording else 135. if elbow else 7000*360/16384
    assert chart.curves.bounds and chart.curves.bounds[2] == raw_min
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
                 (ELBOW_ID, ELBOW_ACTION, "D2F4"), (ELBOW_ID, ELBOW_ACTION, "D2F5"),
                 (ELBOW_ID, ELBOW_ACTION, "D2F7"))
        for i, (key, action, firmware) in enumerate(cases, 1):
            spec = DRIVERS[key]
            assert action in spec.create("OFFLINE").presets() and spec.discover
            fake = Registration(spec.label, lambda port, v=firmware: Fake(port, v), lambda: ["OFFLINE"])
            with patch.dict(DRIVERS, {key: fake}):
                exercise(Path(folder)/firmware, Path(sys.argv[i]) if len(sys.argv) > i else None, firmware)
        opened.assert_not_called()
