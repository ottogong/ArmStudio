"""D2V15 台架的参考参数。只用于配置初始化和展示。"""
JOINTS = ("J1", "J2")
DEVICE_IDS = ("xh09", "mock")
RATIO = 3.5
DESCRIPTION = ("D2V15 固定模型\nJ1 0°、J2 90°，J1 分程 B 从 90° 返回。"
               "臂长 300 / 250 mm，底座 (0, −150) mm。11200 脉冲/圈。"
               "直线与圆共用轨迹时钟。")


def compatible(device_id, joints):
    return device_id in (*DEVICE_IDS, "xh09_feedback", "xh09_elbow_feedback") and tuple(joints) == JOINTS


def parameters(name):
    hardware = dict(step_deg=1.8, microsteps=16, ratio=RATIO)
    short, long, search = {"J1": (10., 2.5, 90/13.125), "J2": (2.5, 1.25, 45/3.28125)}[name]
    return hardware, short, long, search
