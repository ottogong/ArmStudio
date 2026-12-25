"""Exercise WG2 using only a synthetic port and a disposable project."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from hardware_gui import PRESETS, ROOT, MainWindow, Project, RecentProjects, W, spin
from wg2_board import Wire

from studio.hardware import wg2
from studio.hardware.catalog import DRIVERS, Registration
from studio.hardware.wg2_model import ID


def exercise(tmp):
    os.environ["ARMSTUDIO_SETTINGS_DIR"] = str(tmp/"settings")
    project = Project.open(ROOT/"examples/V2_J1_J2").save_as(tmp/"arm")
    window = MainWindow(project, recent=RecentProjects(tmp/"startup.json"))
    window.resize(1340, 820)
    window.show()
    window.workspace.select("layout")
    window.workspace.board.load(PRESETS["实机控制"])
    spin()
    hw = window.hardware
    manage, motion = [window.workbenches[k] for k in ("hardware", "hardware_motion")]
    wire = Wire()
    spec = DRIVERS[ID]
    virtual = Registration(spec.label, spec.create, lambda: ["virtual"])
    with (patch.dict(DRIVERS, {ID: virtual}), patch.object(wg2, "ports", return_value=["virtual"]),
          patch.object(wg2.serial, "Serial", return_value=wire), patch.object(wg2, "time", wire)):
        manage.device.setCurrentIndex(manage.device.findData(ID))
        manage.scan()
        manage.port.setCurrentIndex(1)
        manage.buttons["connect"].click()
        spin(lambda: hw.status()["state"] == "connected", 5)
        manage.refresh()
        motion.refresh()
        assert not hw.status()["enabled"] and set(wire.sent) == {"?"}
        assert not motion.buttons["start"].isEnabled() and motion.buttons["hold"].isHidden()
        assert manage.buttons["script"].isHidden() and motion.buttons["release"].isHidden()
        assert motion.fields["angle"].currentData() == 14.0625
        with patch("studio.hardware_ui._ask", return_value=True):
            manage.buttons["enable"].click()
        motion.refresh()
        assert motion.buttons["start"].isEnabled()
        with patch("studio.hardware_ui._ask", return_value=False):
            motion.buttons["start"].click()
        assert not hw.outcomes() and set(wire.sent) == {"?"}
        for i, (name, code) in enumerate((("wg_wrist", "B1024T2000"), ("wg_close", "CLOSE16"),
                                          ("wg_open", "RELEASE16")), 1):
            motion.action.setCurrentIndex(motion.action.findData(name))
            if name == "wg_wrist":
                motion.fields["direction"].setCurrentIndex(1)
                motion.fields["angle"].setCurrentIndex(2)
            motion.refresh()
            if name == "wg_wrist":
                assert "5.31" in motion.limits.text() and "B" in motion.limits.text()
            else:
                assert "16" in motion.limits.text() and not motion.fields
            with patch("studio.hardware_ui._ask", return_value=True) as question:
                motion.buttons["start"].click()
            assert question.call_count == 1 and "WG2" in question.call_args.args[1]
            spin(lambda expected=i: len(hw.outcomes()) == expected, 4)
            motion.refresh()
            assert hw.status()["telemetry"]["code"] == code and hw.status()["active_drives"] == []
            assert not hw.status()["measured_deg"]
            assert ("2048" if i == 1 else "PWM") in motion.readout.text()
        motion.language.setCurrentIndex(1)
        motion.refresh()
        assert "Reopen" in motion.buttons["start"].text()
        manage.buttons["connect"].click()
        spin(lambda: hw.status()["state"] == "disconnected", 4)
        assert wire.closed and "STOP" not in wire.sent
        assert window.close()
    print("PASS WG2 read-only, confirmation, wrist, gripper, switch language, disconnect")


if __name__ == "__main__":
    app = W.QApplication([])
    with TemporaryDirectory() as folder:
        exercise(Path(folder))
