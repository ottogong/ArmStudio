"""U3 manual operation via Qt controls, with a synthetic UART and disposable project."""
from math import cos, radians, sin
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from hardware_gui import PRESETS, ROOT, MainWindow, Project, RecentProjects, W, spin
from u3_board import GRASP_COUNTS, Wire

from studio.hardware import u3
from studio.hardware.catalog import DRIVERS, Registration
from studio.hardware.contracts import DeviceError
from studio.hardware.u3_model import ID, V2_ID


def confirm(button, accept, firmware):
    assert button.isEnabled()
    with patch("studio.hardware_ui._ask", return_value=accept) as question:
        button.click()
    assert question.call_count == 1 and firmware in question.call_args.args[1]
    return question.call_args.args[2]


def run(window, wire, device):
    v2 = device == V2_ID
    firmware = wire.firmware
    window.resize(1340, 820)
    window.show()
    window.workspace.select("layout")
    window.workspace.board.load(PRESETS["实机控制"])
    spin()
    hw = window.hardware
    manage, motion = [window.workbenches[k] for k in ("hardware", "hardware_motion")]
    manage.device.setCurrentIndex(manage.device.findData(device))
    manage.scan()
    manage.port.setCurrentIndex(manage.port.findData("virtual"))
    assert manage.device.currentData() == device and manage.port.currentData() == "virtual"
    manage.buttons["connect"].click()
    spin(lambda: hw.status()["state"] == "connected", 5)
    manage.refresh()
    motion.refresh()
    start = motion.buttons["start"]
    assert not hw.status()["enabled"] and set(wire.sent) == {"?"}
    assert not start.isEnabled() and manage.buttons["script"].isHidden()
    assert motion.buttons["hold"].isHidden() and motion.buttons["release"].isHidden()
    assert motion.action.currentData() == "u3_line"
    assert motion.fields["distance"].currentData() == 10
    bearing = motion.fields["bearing"]
    if v2:
        assert isinstance(bearing, W.QSpinBox)
        assert (bearing.minimum(), bearing.maximum(), bearing.singleStep()) == (0, 359, 1)
        bearing.setValue(45)
    else:
        assert bearing.currentData() == 45
        assert [bearing.itemData(i) for i in range(bearing.count())] == list(range(0, 360, 45))
    confirm(manage.buttons["enable"], False, firmware)
    assert not hw.status()["enabled"]
    confirm(manage.buttons["enable"], True, firmware)
    motion.refresh()
    try:
        hw.claim_script()
    except DeviceError as exc:
        assert exc.code == "unsupported"
    else:
        raise AssertionError("U3 must reject script control even after manual enable")
    assert not hw.status()["script_owned"]
    detail = confirm(start, False, firmware)
    for token in ("307.1, 107.1", "+45.0°", "+46.67°"):
        assert token in detail and token in motion.limits.text()
    assert not hw.outcomes() and set(wire.sent) == {"?"}

    # One explicit approval per operation. G35 closes and reopens at the tip.
    bearings = [*range(0, 360, 45), 17, 359] if v2 else [0, 180]
    cases = [("u3_line", {}, "L10A45", (86, 188, 1062))]
    if v2:
        cases.append(("u3_line", {"bearing": 17}, "L10A17", (36, 174, 436)))
    cases.extend(("u3_grasp", {"bearing": a}, f"G35A{a}", GRASP_COUNTS[a]) for a in bearings)
    cases.extend((
        ("u3_j1", {"angle": 15}, "S15", (934, 0, 0)),
        ("u3_j2", {"angle": 90}, "E90", (0, 5600, 0)),
        ("wg_wrist", {"direction": "B", "angle": 45}, "B512T2000", (0, 0, 1024)),
        ("wg_close", {}, "CLOSE16", (0, 0, 0)),
        ("wg_open", {}, "RELEASE16", (0, 0, 0)),
    ))
    for i, (action, fields, code, pulses) in enumerate(cases, 1):
        motion.action.setCurrentIndex(motion.action.findData(action))
        assert motion.action.currentData() == action
        for key, value in fields.items():
            box = motion.fields[key]
            if key == "bearing" and v2:
                assert isinstance(box, W.QSpinBox)
                assert (box.minimum(), box.maximum(), box.singleStep()) == (0, 359, 1)
                box.setValue(value)
                assert box.value() == value
            else:
                box.setCurrentIndex(box.findData(value))
                assert box.currentData() == value
        motion.refresh()
        if action == "u3_grasp":
            assert set(motion.fields) == {"bearing"}
            box = motion.fields["bearing"]
            if not v2:
                assert [box.itemData(k) for k in range(box.count())] == [0, 180]
            preview = confirm(start, False, firmware)
            a = fields["bearing"]
            xy = f"{300 + 35*cos(radians(a)):.1f}, {100 + 35*sin(radians(a)):.1f}"
            aligned = f"{(a+90)%180-90:+.1f}°"
            for token in (xy, aligned):
                assert token in preview and token in motion.limits.text(), (a, token, preview)
            if a == 0:
                assert "+8.09°" in preview
            if v2:
                assert "不放方块" in preview and "方块平放在终点" not in preview
            else:
                assert "50 mm" in preview
            assert len(hw.outcomes()) == i-1 and f"PREP {code}" not in wire.sent
        detail = confirm(start, True, firmware)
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
            assert any(s["telemetry"]["phase"] == "ALIGN"
                       and abs(s["commanded_deg"]["J3"] - fields.get("bearing", 45)) < .045
                       for s in samples)
        elif action == "u3_grasp":
            servo = [s for s in samples if "MG90S" in s["active_drives"]]
            assert [s["telemetry"]["phase"] for s in servo] == ["CLOSE", "CLOSE", "OPEN", "OPEN"]
            assert all(s["telemetry"]["index"] == 1000 and s["telemetry"]["pwm"] for s in servo)
            assert [s["telemetry"]["pwm"] for s in servo] == [1352, 860, 860, 1352]
            assert all(s["commanded_deg"] == servo[0]["commanded_deg"] for s in servo)
            phases = [s["telemetry"]["phase"] for s in samples]
            assert phases.index("WAIT") < phases.index("CLOSE") < phases.index("OPEN") < phases.index("BACK")
            if fields["bearing"] not in (0, 180):
                assert phases.index("ALIGN") < phases.index("FEED") < phases.index("BACK") < phases.index("HOME")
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


def exercise(tmp, device, firmware):
    os.environ["ARMSTUDIO_SETTINGS_DIR"] = str(tmp/"settings")
    project = Project.open(ROOT/"examples/V2_J1_J2").save_as(tmp/"arm")
    wire = Wire(firmware=firmware)
    spec = DRIVERS[device]
    virtual = Registration(spec.label, spec.create, lambda: ["virtual"])
    with (patch.dict(DRIVERS, {device: virtual}), patch.object(u3, "ports", return_value=["virtual"]),
          patch.object(u3.serial, "Serial", return_value=wire), patch.object(u3, "time", wire)):
        window = MainWindow(project, recent=RecentProjects(tmp/"startup.json"))
        try:
            run(window, wire, device)
        finally:
            window.close()
    print(f"PASS {firmware} offline UI: read-only, manual only, refusal, 10 mm at 45 deg, "
          "tip grip and reopen, J1/J2/J3, MG90S, translation, disconnect")


if __name__ == "__main__":
    app = W.QApplication([])
    for device, firmware in ((ID, "U3V1"), (V2_ID, "U3V2")):
        with TemporaryDirectory() as folder:
            exercise(Path(folder), device, firmware)
