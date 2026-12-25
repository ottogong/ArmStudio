"""Exercise the measurement layout against synthetic, isolated D2F3 replies."""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import serial
from PySide6 import QtGui as G, QtWidgets as W

from hardware_gui import ROOT, MainWindow, RecentProjects, Project, PRESETS, spin
from d2f_history import run
from studio.hardware.catalog import DRIVERS, Registration
from studio.hardware.d2f import D2FDriver
from studio.hardware.d2f_model import ID
from studio.hardware.d2f_protocol import GOALS


class Fake(D2FDriver):
    def connect(self):
        self.data = dict(firmware="D2F3", mode="NONE", phase="IDLE", reason="IDLE", enabled=0, ready=1,
                         age_ms=5, seq=100, errors=0, retries=0, pins_ok=1, holding=False, steps=0,
                         j1=45.00, j2=180.00, delta=0., drift=0., released=None, remaining_ms=0)
        return self.status()

    def status(self):
        return self.data.copy()

    def hold(self, cancel):
        self.data.update(holding=True, mode="LOCK", phase="HELD", reason="HELD", enabled=3,
                         unheld=.022, remaining_ms=110000)
        return self.status()

    def execute(self, action, params, cancel, progress):
        mode = "S"+str(params["angle"])
        for row in run("D2F3", mode, GOALS[mode], 10):
            if row["event"] == "reply":
                self.data = dict(row["status"], holding=True, enabled=3, firmware="D2F3")
                progress(self.status())
        return self.status()

    def release(self):
        self.data.update(holding=False, enabled=0, released=.022, remaining_ms=0)
        return self.status()

    def disconnect(self):
        pass


def exercise(tmp, picture):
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
    manage.device.setCurrentIndex(manage.device.findData(ID))
    motion.refresh()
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
    with patch("studio.hardware_ui._ask", return_value=False):
        motion.buttons["start"].click()
    assert not hw.outcomes()
    for i, angle in enumerate((15, 45, 90)):
        motion.fields["angle"].setCurrentIndex(i)
        motion.refresh()
        assert f"{angle}°" in motion.buttons["start"].text()
        with patch("studio.hardware_ui._ask", return_value=True):
            motion.buttons["start"].click()
        spin(lambda: len(hw.outcomes()) == i+1)
        motion.refresh()
        assert motion.outcomes.item(i, 1).text() != "—"
    chart.history.click()
    chart.slider.setValue(chart.slider.maximum())
    manage.refresh()
    spin()
    assert chart.a and chart.curves.bounds and chart.a.frames[-1]["measured_deg"] == {"J1": 0.}
    assert chart.projection.pose(chart.a.frames[-1], "measured")["J2"] > 1.56
    if picture:
        assert window.grab().save(str(picture))
    chart.metric_box.setCurrentIndex(chart.metric_box.findData("sensor"))
    chart.axis.setCurrentText("J2")
    assert chart.curves.bounds and chart.curves.bounds[2] == 7000*360/16384
    motion.buttons["release"].click()
    spin(lambda: hw.status()["state"] == "connected")
    motion.refresh()
    assert "0.022" in motion.readout.text() and not motion.buttons["start"].isEnabled()
    assert window.close()
    print("PASS D2F3 layout, read-only connection, cancelled prompt, all presets, history, J6 and release")


if __name__ == "__main__":
    from studio.experiment_movie import _film_font
    app = W.QApplication([])
    app.setFont(G.QFont(_film_font(app), 9))
    with TemporaryDirectory() as folder, patch.dict(DRIVERS, {ID: Registration("XH09 · MT6701 (OFFLINE)", Fake,
                                                                            lambda: ["OFFLINE"])}), \
            patch.object(serial, "Serial", side_effect=AssertionError) as opened:
        exercise(Path(folder), Path(sys.argv[1]) if len(sys.argv) > 1 else None)
        opened.assert_not_called()
