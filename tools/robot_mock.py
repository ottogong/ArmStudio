"""Run from the source tree, or copy the file into a project to use the editor."""
from pathlib import Path
import sys
from time import sleep


def line_demo(device):
    status = device.status()
    if not status["is_mock"] or not status["script_allowed"]:
        print("仅演示模拟设备。请连接 MockRobot，允许当前工程控制，再授权本次编辑器入口。")
        return
    print(device.capabilities())
    print(device.motion_profile())
    device.hold(confirmed=True)
    sleep(1.1)
    device.test_line(angle=90, distance=35, confirmed=True)
    completed = device.wait()
    print("模拟 STEP 计数", completed["pulses"])
    print(device.joints())
    device.release()


if __name__ == "__main__":
    if "robot" in globals():
        line_demo(robot)
    else:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from studio.hardware.api import mock_robot
        with mock_robot() as simulated:
            line_demo(simulated)
