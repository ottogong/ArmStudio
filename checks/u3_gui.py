"""U3V1 manual operation via Qt controls, with a synthetic UART and disposable project."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from hardware_gui import PRESETS, ROOT, MainWindow, Project, RecentProjects, W, spin
from u3_board import Wire

from studio.hardware import u3
from studio.hardware.catalog import DRIVERS, Registration
from studio.hardware.contracts import DeviceError
from studio.hardware.u3_model import ID


def confirm(button, accept):
    assert button.isEnabled()
    with patch("studio.hardware_ui._ask", return_value=accept) as question:
        button.click()
    assert question.call_count == 1 and "U3V1" in question.call_args.args[1]
    return question.call_args.args[2]


def run(window, wire):
    window.resize(1340, 820)
    window.show()
    window.workspace.select("layout")
    window.workspace.board.load(PRESETS["实机控制"])
    spin()
    hw = window.hardware
    manage, motion = [window.workbenches[k] for k in ("hardware", "hardware_motion")]
    manage.device.setCurrentIndex(manage.device.findData(ID))
    manage.scan()
    manage.port.setCurrentIndex(manage.port.findData("virtual"))
    assert manage.device.currentData() == ID and manage.port.currentData() == "virtual"
    manage.buttons["connect"].click()
    spin(lambda: hw.status()["state"] == "connected", 5)
    manage.refresh()
    motion.refresh()
    start = motion.buttons["start"]
    assert not hw.status()["enabled"] and set(wire.sent) == {"?"}
    assert not start.isEnabled() and manage.buttons["script"].isHidden()
    assert motion.buttons["hold"].isHidden() and motion.buttons["release"].isHidden()
    assert motion.action.currentData() == "u3_line"
    assert {k: w.currentData() for k, w in motion.fields.items()} == {"distance": 10, "bearing": 45}
    assert [motion.fields["bearing"].itemData(i) for i in range(8)] == list(range(0, 360, 45))
    confirm(manage.buttons["enable"], False)
    assert not hw.status()["enabled"]
    confirm(manage.buttons["enable"], True)
    motion.refresh()
    try:
        hw.claim_script()
    except DeviceError as exc:
        assert exc.code == "unsupported"
    else:
        raise AssertionError("U3V1 must reject script control even after manual enable")
    assert not hw.status()["script_owned"]
    detail = confirm(start, False)
    for token in ("307.1, 107.1", "+45.0°", "+46.67°"):
        assert token in detail and token in motion.limits.text()
    assert not hw.outcomes() and set(wire.sent) == {"?"}

    # One explicit approval per operation. G35 closes and reopens at the tip.
    cases = (
        ("u3_line", {}, "L10A45", (86, 188, 1062)),
        ("u3_grasp", {"bearing": 0}, "G35A0", (30, 530, 184)),
        ("u3_j1", {"angle": 15}, "S15", (934, 0, 0)),
        ("u3_j2", {"angle": 90}, "E90", (0, 5600, 0)),
        ("wg_wrist", {"direction": "B", "angle": 45}, "B512T2000", (0, 0, 1024)),
        ("wg_close", {}, "CLOSE16", (0, 0, 0)),
        ("wg_open", {}, "RELEASE16", (0, 0, 0)),
    )
    for i, (action, fields, code, pulses) in enumerate(cases, 1):
        motion.action.setCurrentIndex(motion.action.findData(action))
        assert motion.action.currentData() == action
        for key, value in fields.items():
            box = motion.fields[key]
            box.setCurrentIndex(box.findData(value))
            assert box.currentData() == value
        motion.refresh()
        if action == "u3_grasp":
            assert set(motion.fields) == {"bearing"}
            box = motion.fields["bearing"]
            assert [box.itemData(k) for k in range(box.count())] == [0, 180]
            preview = confirm(start, False)
            assert "335.0, 100.0" in preview and "+8.09°" in preview and "50 mm" in preview
            assert len(hw.outcomes()) == 1 and "PREP G35A0" not in wire.sent
        detail = confirm(start, True)
        assert "_prompt" not in detail and action not in detail
        spin(lambda: len(hw.outcomes()) == i, 5)
        motion.refresh()
        status = hw.status()
        assert status["state"] == "connected" and status["active_drives"] == []
        assert status["telemetry"]["code"] == code and status["telemetry"]["phase"] == "DONE"
        assert status["pulses"] == dict(zip(("J1", "J2", "J3"), pulses))
        assert " / ".join(map(str, pulses)) in motion.readout.text()
        assert status["commanded_deg"] == {"J1": 0, "J2": 90, "J3": 0}
        assert not status["measured_deg"]
        samples = [s for s in hw.records() if s["event"] == "sample"
                   and s["motion_id"] == status["motion_id"]]
        if action == "u3_line":
            assert all(not s["telemetry"]["pwm"] for s in samples)
            assert any(s["telemetry"]["phase"] == "ALIGN" and s["commanded_deg"]["J3"] == 45
                       for s in samples)
        elif action == "u3_grasp":
            servo = [s for s in samples if "MG90S" in s["active_drives"]]
            assert [s["telemetry"]["phase"] for s in servo] == ["CLOSE", "CLOSE", "OPEN", "OPEN"]
            assert all(s["telemetry"]["index"] == 1000 and s["telemetry"]["pwm"] for s in servo)
        elif action == "u3_j2":
            assert [s["commanded_deg"]["J2"] for s in samples
                    if s["telemetry"]["phase"] == "WAIT"] == [45, 135]
    motion.language.setCurrentIndex(1)
    motion.refresh()
    assert "Reopen" in motion.action.currentText()
    motion.action.setCurrentIndex(motion.action.findData("u3_line"))
    motion.refresh()
    assert "u3_" not in motion.action.currentText() + motion.limits.text()
    manage.buttons["connect"].click()
    spin(lambda: hw.status()["state"] == "disconnected", 4)
    assert wire.closed and "STOP" not in wire.sent
    assert [cmd[5:] for cmd in wire.sent if cmd.startswith("PREP ")] == [case[2] for case in cases]
    assert sum(cmd.startswith("GO ") for cmd in wire.sent) == len(cases)


def exercise(tmp):
    os.environ["ARMSTUDIO_SETTINGS_DIR"] = str(tmp/"settings")
    project = Project.open(ROOT/"examples/V2_J1_J2").save_as(tmp/"arm")
    wire = Wire()
    spec = DRIVERS[ID]
    virtual = Registration(spec.label, spec.create, lambda: ["virtual"])
    with (patch.dict(DRIVERS, {ID: virtual}), patch.object(u3, "ports", return_value=["virtual"]),
          patch.object(u3.serial, "Serial", return_value=wire), patch.object(u3, "time", wire)):
        window = MainWindow(project, recent=RecentProjects(tmp/"startup.json"))
        try:
            run(window, wire)
        finally:
            window.close()
    print("PASS U3V1 offline UI: read-only, manual only, refusal, 10 mm at 45 deg, "
          "tip grip and reopen, J1/J2/J3, MG90S, translation, disconnect")


if __name__ == "__main__":
    app = W.QApplication([])
    with TemporaryDirectory() as folder:
        exercise(Path(folder))
