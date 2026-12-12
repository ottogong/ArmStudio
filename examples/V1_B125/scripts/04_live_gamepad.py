"""F5 手柄点动。先让外部程序持续发布到本工程的 input/gamepad-state.json。"""
from pathlib import Path
from studio.gamepad_input import run_joint_jog

SOURCE = Path(arm.project_dir()) / "input/gamepad-state.json"
# 改这里可选输入轴、对应的仿真关节和满杆角速度（rad/s）。
RATES = {"LX": ("J1", .45), "LY": ("J2", .45)}

# 松开使能并回中，再按住使能点动。失联后重新 F5，按同样顺序接管。
run_joint_jog(arm, SOURCE, RATES, duration=30., model="一代 B125", lead=.04,
              period=.025, stop_on_loss=True, feedback=False)
