"""Real Qt controls and F5 subprocess on a temporary project. Mock device only."""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import perf_counter, sleep
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6 import QtWidgets as W, QtGui as G
import serial

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from studio.editor_api import context, candidates, ROBOT_METHODS, robot_example
from studio.firmware_serial import Reader
from studio.hardware.ports import PortLease
from studio.hardware.mock import MockRobotDriver
from studio.project import Project
from studio.recent_projects import RecentProjects
from studio.region_layout import PRESETS
from studio.ui import MainWindow
from studio.workbench_editor_api import ApiReference


def spin(condition=lambda:True, timeout=20):
    start = perf_counter()
    while True:
        W.QApplication.processEvents()
        sleep(.009)
        if condition():
            return
        assert perf_counter()-start < timeout, "timeout"


def exercise(folder, pictures):
    os.environ["ARMSTUDIO_SETTINGS_DIR"] = str(folder/"settings")
    project = Project.open(ROOT/"examples/V2_J1_J2").save_as(folder/"arm")
    main = MainWindow(project,recent=RecentProjects(folder/"startup.json"))
    main.resize(1360,825)
    main.show()
    main.workspace.select("layout")
    board = main.workspace.board
    board.load(PRESETS["实机控制"])
    spin()
    s = main.hardware
    driver = s._driver
    assert isinstance(driver, MockRobotDriver) and driver.opens == 0
    manage = main.workbenches["hardware"]
    motion = main.workbenches["hardware_motion"]
    assert not motion.buttons["start"].isEnabled()
    manage.device.setCurrentIndex(manage.device.findData("xh09"))
    assert not s.status()["is_mock"] and s.status()["state"] == "disconnected"
    manage.device.setCurrentIndex(manage.device.findData("mock"))
    manage.buttons["connect"].click()
    spin(lambda: s.status()["state"] == "connected")
    driver = s._driver
    assert driver.opens == 1 and not s.status()["enabled"]
    manage.refresh()
    manage.buttons["enable"].click()
    motion.refresh()
    motion.action.setCurrentIndex(motion.action.findData("test_line"))
    for key, value in (("angle",90),("distance",35)):
        box = motion.fields[key]
        box.setCurrentIndex(box.findData(value))
    motion.language.setCurrentIndex(1)
    motion.set_theme("contrast")
    assert motion.buttons["start"].text() == "Run once"
    motion.buttons["hold"].click()
    spin(lambda: s.status()["state"] == "holding")
    before = driver.beats
    sleep(1.1)  # Simulated UI stall, including the render loop.
    assert driver.beats >= before+6
    motion.language.setCurrentIndex(0)
    motion.set_theme("standard")
    motion.buttons["start"].setText("任意可替换文字")
    motion.buttons["start"].click()
    spin(lambda: driver.starts == 1 and bool(s.status()["pulses"]))
    motion.retranslate()
    manage.refresh()
    assert main.runner.hardware is s
    if pictures:
        pictures.mkdir(parents=True,exist_ok=True)
        assert main.grab().save(str(pictures/"device.png"))
    main.show_tool("hardware_motion",floating=True)
    spin()
    assert main.workbenches["hardware_motion"] is motion
    motion.close()
    spin()
    main.show_tool("hardware_motion",floating=True)
    spin(lambda:s.status()["state"]=="holding")
    assert s.status()["pulses"] == {"J1":416,"J2":446}
    manage.refresh()
    manage.buttons["release"].click()
    spin(lambda:s.status()["state"]=="connected")
    assert not s.status()["commanded_deg"]
    for key in ("hardware_log","hardware_records"):
        win = main.show_tool(key,floating=True)
        spin(lambda:bool(win.log.toPlainText()))
        win.close()
    for repeat in range(2):
        for layout in ("运动与反馈","并排视图","实机控制"):
            board.load(PRESETS[layout])
            spin()
            for area in board.leaves():
                if area.kind.startswith("hardware"):
                    assert main.workbenches[area.kind].isVisible()
            if layout=="运动与反馈" and not repeat:
                feedback = main.workbenches["hardware_feedback"]
                feedback.history.click()
                middle = next(index for index, row in enumerate(feedback.a.frames)
                              if row["telemetry"].get("index")==25)
                feedback.slider.setValue(middle)
                spin()
                assert feedback.last_poses["commanded"] and feedback.last_poses["measured"]
                if pictures:
                    assert main.grab().save(str(pictures/"comparison.png"))
        main.workspace.select("program")
        spin()
        main.workspace.select("layout")
        spin()
    main._transport("reset")
    assert driver.opens == 1 and driver.starts == 1
    assert s.status()["enabled"]
    print("PASS translated controls, UI stall, logs, alternating layouts and reconnect isolation",flush=True)

    editor = main.show_tool("editor",floating=True)
    editor.new()
    script = project.root/"scripts"/"mock_device.py"
    script.parent.mkdir(exist_ok=True)
    script.write_text((ROOT/"tools/robot_mock.py").read_text(encoding="utf8"),encoding="utf8")
    editor.open_path(script)
    editor.project_sources.pin_current()
    assert set(n for n,_,_ in candidates(context("robot."),main.session)) == set(ROBOT_METHODS)
    assert context("# robot.") is None and context("arm.robot.") is None
    assert context("robot.te").replacement("test_line","")[0] == "test_line()"
    help_box = ApiReference(editor)
    help_box.search.setText("robot.test_line")
    assert help_box.list.count() == 1 and "robot.test_line(" in help_box.source.toPlainText()
    for name in ROBOT_METHODS:
        compile(robot_example(name), "F1", "exec")
    help_box.close()
    editor.actions["run"].trigger()
    spin(lambda: not main.runner.active)
    assert main.runner.last_result == "脚本完成", main.runner.last_failure
    assert driver.starts == 1 and "仅演示模拟设备" in editor.output.toPlainText()
    manager = main.workbenches["hardware"]
    manager.refresh()
    with patch("studio.hardware_ui._ask",return_value=True) as ask:
        manager.buttons["script"].click()
        assert ask.call_count == 1, manager.notice.text()
        spin(lambda: not main.runner.active)
    assert main.runner.last_result == "脚本完成", main.runner.last_failure
    spin(lambda:s.status()["state"]=="connected")
    assert not s.status()["enabled"] and driver.starts == 2
    print("PASS editor, fixed entry, F1, read-only F5 and one authorized script",flush=True)

    entry = project.root/"scripts"/"interrupt.py"
    for reason in ("read_only","abort","failure","lost","exit"):
        source = 'assert arm.robot()\nimport os, time\n'
        if reason=="read_only":
            source += ('import serial\ntry:\n    serial.Serial("mock-port-denied")\n'
                       'except serial.SerialException as e:\n    assert "F5" in str(e)\n'
                       'try:\n    robot.hold(confirmed=True)\n'
                       'except ValueError as e:\n    assert "permission" in str(e)\n'
                       'else:\n    raise AssertionError\n')
        else:
            source += 'robot.hold(confirmed=True)\n'
            source += {"abort":"time.sleep(20)", "lost":"time.sleep(20)",
                       "failure":"raise RuntimeError('test')","exit":"os._exit(2)"}[reason]
        entry.write_text(source,encoding="utf8")
        s.enable(True)
        main.runner.start(entry,device_control=reason!="read_only")
        if reason in ("abort","lost"):
            spin(lambda:s.status()["state"]=="holding")
            if reason=="abort":
                main.runner.stop()
            else:
                driver.inject("disconnect")
                spin(lambda:s.status()["state"]=="fault")
                assert not s.status()["enabled"]
                main.runner.stop()
                s.connect().result(2)
        spin(lambda:not main.runner.active and s.status()["state"]=="connected")
        if reason=="read_only":
            assert main.runner.last_result=="脚本完成" and s.status()["enabled"], main.runner.last_failure
        else:
            assert not s.status()["enabled"]
        assert not s.status()["telemetry"]["holding"] and driver.starts==2
    print("PASS F5 isolation, abort, error, disconnect, abnormal process exit",flush=True)

    for label in ("实机控制","运动与反馈"):
        board.load(PRESETS[label])
        spin()
    board.load(PRESETS["实机控制"])
    board.store.save("设备布局",board.root.dump(),board.panels)
    assert main.close()
    spin()
    assert not driver.connected
    other = MainWindow(project,recent=RecentProjects(folder/"startup.json"))
    other.show()
    other.workspace.select("layout")
    spin()
    assert other.workspace.board.root.dump() == PRESETS["实机控制"]
    assert other.hardware.status()["state"]=="disconnected" and not other.hardware.status()["enabled"]
    # Simulate a physical device entirely in memory. Rejecting either prompt cannot
    # be bypassed by the control state or a change to the button label.
    class FakeBench(MockRobotDriver):
        def capabilities(self):
            return dict(super().capabilities(), is_mock=False)
    fake = FakeBench()
    hw = other.hardware
    hw.select(fake)
    hw.connect().result(2)
    hw.enable(True)
    motion = other.workbenches["hardware_motion"]
    motion.refresh()
    with patch("studio.hardware_ui._ask", return_value=False) as question:
        motion.buttons["hold"].click()
        assert question.call_count==1 and hw.status()["state"]=="connected"
    with patch("studio.hardware_ui._ask", side_effect=[True,False]) as question:
        motion.action.setCurrentIndex(motion.action.findData("test_circle"))
        radius = motion.fields["radius"]
        radius.setCurrentIndex(radius.findData(100))
        motion.buttons["start"].click()
        assert question.call_count==2 and not fake.starts
    with patch("studio.hardware_ui._ask", return_value=True):
        motion.buttons["hold"].click()
        spin(lambda:hw.status()["state"]=="holding")
    assert not fake.starts
    assert other.close()
    assert not fake.connected
    lease = PortLease("COM123")
    lease.acquire()
    try:
        rx = Reader("com123",115200,None)
        rx.start()
        assert rx.wait(1500)
        assert not rx.feed.connected
    finally:
        lease.release()
    print("PASS saved layout and monitor arbitration",flush=True)


if __name__=="__main__":
    app = W.QApplication([])
    app.setQuitOnLastWindowClosed(False)
    from studio.experiment_movie import _film_font
    app.setFont(G.QFont(_film_font(app),9))
    with TemporaryDirectory() as folder, patch.object(serial,"Serial",side_effect=AssertionError), \
            patch.object(serial,"serial_for_url",side_effect=AssertionError) as opened:
        exercise(Path(folder), Path(sys.argv[1]) if len(sys.argv)>1 else None)
        opened.assert_not_called()
