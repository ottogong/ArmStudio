"""通过正式菜单和 Qt 键盘事件检查手柄。实体设备只调用枚举接口。"""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep

from PySide6 import QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
from studio.gamepad import Binding, PadState, _Pad, decode, validate
from studio.project import Project
from studio.ui import MainWindow


def main():
    app = W.QApplication.instance() or W.QApplication([])
    report = {}
    with TemporaryDirectory(prefix="arm-gamepad-") as tmp:
        project = Project.open(APP / "examples/Arm500_R2").save_as(Path(tmp) / "R2")
        main = MainWindow(project)
        main.show()
        app.processEvents()
        main.physics_timer.stop()
        main.display_timer.stop()
        action = main.findChild(G.QAction, "action_gamepad")
        action.trigger()
        app.processEvents()
        pad = main.workbenches["gamepad"]
        session = main.session
        report["physical_xinput_slots"] = pad.xinput.devices()
        report["xinput_dll"] = pad.xinput.dll._name if pad.xinput.dll is not None else None
        assert pad.source.currentData() == "sim" and pad.jog.phase == "off"
        assert "jaw_follower" not in pad.joints
        raw = _Pad(0x0100, 255, 0, -32768, 32767, 0, -16384)
        normalized = decode(raw)
        assert normalized.enable and normalized.axes == {"LX":-1., "LY":1., "RX":0., "RY":-.5, "RT-LT":-1.}
        report["xinput_normalization"] = normalized.axes
        pad.save_button.click()
        assert (project.root / "input/gamepad.json").is_file()
        jaw, rate, unit, _ = pad.rows["RY"]
        assert jaw.currentData() == "jaw" and unit.text() == "m/s"
        for twin in ("J1", "jaw_follower"):
            try:
                validate([Binding("LX", "J1", .8), Binding("LY", twin, .8)], session.joints(), .15)
            except ValueError:
                pass
            else:
                raise AssertionError(twin)
        before = session.joints()
        press = lambda key: QTest.keyPress(pad.keyboard, key)
        release = lambda key: QTest.keyRelease(pad.keyboard, key)

        def tick(n=1):
            for _ in range(n):
                session.advance(10)  # 20 ms of actual MuJoCo physics
                pad.poll()

        def start():
            pad.start_button.click()
            pad.frequency.stop()  # deterministic intervals, same poll slot
            assert pad.jog.phase == "ready", pad.status.text()

        start()
        press(Qt.Key_D)
        tick(3)
        assert session.command_timestamp is None
        press(Qt.Key_Space)
        tick(2)
        assert session.command_timestamp is None and pad.jog.phase == "neutral"
        release(Qt.Key_D)
        release(Qt.Key_Space)
        tick()
        press(Qt.Key_Space)
        press(Qt.Key_D)
        press(Qt.Key_Down)
        tick(15)
        during = session.joints()
        assert during["J1"]["target"] > before["J1"]["target"] + .20
        assert during["J1"]["value"] > before["J1"]["value"] + .10
        assert before["jaw"]["target"] - during["jaw"]["target"] > .0032
        assert before["jaw"]["value"] - during["jaw"]["value"] > .0015
        report["keyboard_jog_0.30_sim_s"] = {name:{k: [before[name][k], during[name][k]]
                                              for k in ("target", "value")} for name in ("J1","jaw")}
        assert pad.grab().save(str(APP / "evidence/gamepad-window.png"))
        release(Qt.Key_Space)
        tick()
        held = session.joints()
        for name in ("J1", "jaw"):
            assert abs(held[name]["value"] - held[name]["target"]) < 1e-10
        stamp = session.command_timestamp
        press(Qt.Key_Space)
        tick()
        assert session.command_timestamp == stamp
        release(Qt.Key_D)
        release(Qt.Key_Down)
        release(Qt.Key_Space)
        tick()
        assert pad.jog.phase == "ready"
        press(Qt.Key_Space)
        press(Qt.Key_Down)
        tick(36)
        assert session.joints()["jaw"]["target"] == 0.
        report["jaw_limit_m"] = session.joints()["jaw"]["target"]
        pad.jog.poll(None)
        assert pad.jog.phase == "off" and not pad.jog.moving
        stamp = session.command_timestamp
        pad.jog.poll(PadState({"RY":1.}, True))
        assert session.command_timestamp == stamp
        pad.release_control()
        report["disconnect_hold_and_rearm"] = True
        start()
        press(Qt.Key_Space)
        press(Qt.Key_D)
        tick(2)
        session.schedule([(.16, {"J1": .60})])
        stamp = session.command_timestamp
        tick(2)
        assert session.trajectory_active and session.command_timestamp == stamp and pad.jog.phase == "off"
        session.advance(100)
        assert not session.trajectory_active and session.joints()["J1"]["target"] == .60
        report["trajectory_won_target_rad"] = .60
        pad.release_control()
        start()
        tick()
        pad.jog.poll(PadState({"LX": .10}, True))
        assert not pad.jog.moving
        tick()
        press(Qt.Key_Space)
        press(Qt.Key_D)
        tick(2)
        session.set_target("J1", .72)
        stamp = session.command_timestamp
        tick()
        assert session.command_timestamp == stamp and session.joints()["J1"]["target"] == .72
        report["manual_command_won_rad"] = .72
        pad.release_control()
        start()
        press(Qt.Key_Space)
        press(Qt.Key_D)
        tick(2)
        source = project.root / "scripts/gamepad_takeover.py"
        source.write_text("arm.trajectory([(.1, {'J1': .65})])\nprint('script-jog-check')\n",encoding="utf8")
        main.run_script(source)
        assert main.runner.active and pad.jog.phase == "off"
        pad.start_button.click()
        assert pad.jog.phase == "off" and "脚本" in pad.status.text()
        end = monotonic()+20
        while main.runner.active and monotonic() < end:
            main.runner.poll()
            session.advance(3)
            sleep(.003)
        assert not main.runner.active and "script-jog-check" in main.console.toPlainText(), main.console.toPlainText()
        assert session.joints()["J1"]["target"] == .65
        report["actual_script_finished_target_rad"] = .65
        pad.release_control()
        start()
        press(Qt.Key_Space)
        press(Qt.Key_D)
        tick(3)
        pad.close()
        assert pad.jog.phase == "off"
        action.trigger()
        app.processEvents()
        pad = main.workbenches["gamepad"]
        choice = pad.rows["LX"][0]
        choice.setCurrentIndex(0)
        choice, speed, _, inverse = pad.rows["RT-LT"]
        choice.setCurrentIndex(choice.findData("J1"))
        assert speed.isEnabled() and inverse.isEnabled()
        speed.setValue(.4)
        inverse.setChecked(True)
        pad.save_button.click()
        pad.close()
        action.trigger()
        pad = main.workbenches["gamepad"]
        choice, speed, _, inverse = pad.rows["RT-LT"]
        assert choice.currentData() == "J1" and inverse.isChecked() and speed.value() == .4
        start()
        before = session.joints()["J1"]["value"]
        press(Qt.Key_Space)
        press(Qt.Key_E)
        tick(5)
        assert abs(before - session.joints()["J1"]["target"] - .04) < .01
        report["saved_inverted_trigger_rad_s"] = speed.value()
        project2 = Project.open(APP / "examples/bench").save_as(Path(tmp) / "教学")
        main.open_project(project2.root / "project.json")
        assert pad.jog.phase == "off"
        action.trigger()
        pad2 = main.workbenches["gamepad"]
        assert pad2.jog.session is main.session and pad2.jog.phase == "off" and "J1" not in pad2.joints
        report["project_switch"] = list(pad2.joints)
        main.close()
    (APP / "evidence/gamepad.json").write_text(json.dumps(report, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()
