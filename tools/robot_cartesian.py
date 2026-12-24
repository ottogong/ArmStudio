"""Virtual Cartesian example. Run here or copy to a project and use a single script grant."""
from pathlib import Path
import sys


def demo(device):
    state = device.status()
    if not (state["device_id"] == "cartesian" and state["is_mock"] and state["script_allowed"]):
        print("只读演示。请选择并连接 VirtualCartesianRobot，允许工程控制并授权本次脚本。")
        return
    print(device.capabilities()["axes"])
    print(device.motion_profile()["joints"])
    device.execute("move_xyz", x=40., y=20., z=10., feed=80., confirmed=True)
    print("虚拟行程时间 (s)", device.wait()["sample_time_s"])
    print("到达目标 (mm)", device.joints())
    device.execute("park", feed=60., confirmed=True)
    print("虚拟原点 (mm)", device.wait()["commanded_mm"])


if __name__ == "__main__":
    if "robot" in globals():
        demo(robot)
    else:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from studio.hardware.api import mock_robot
        from studio.hardware.cartesian import VirtualCartesianRobot
        with mock_robot(VirtualCartesianRobot()) as simulated:
            demo(simulated)
