"""V2 零附加载荷：从本工程的本地 JSON 读取两轴手柄输入，点动仿真。"""
from math import radians
from pathlib import Path
from studio.gamepad_input import run_joint_jog

# 满杆角速度，正 LX 增大肩角，正 LY 增大肘角。
RATES = {"LX": ("J1", radians(25)), "LY": ("J2", radians(20))}
SOURCE = Path(arm.project_dir()) / "input/gamepad-state.json"

if arm.transmission()["payload_kg"] != 0:
    raise ValueError("本实验需要端面附加载荷为 0 kg。请在“模型 → V2 传动与负载”中确认。")

run_joint_jog(arm, SOURCE, RATES, duration=30.0, model="V2 双轴裸臂",
              lead=radians(2), period=.02)
