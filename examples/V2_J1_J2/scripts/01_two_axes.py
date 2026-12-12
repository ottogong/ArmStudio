"""分别转动肩和肘，再让两轴一起返回 CAD 展示姿态。"""
from math import degrees, radians


def report(label):
    joints = arm.joints()
    x, y, z = arm.pose()["pos"]
    print(f"{label}  J1 {degrees(joints['J1']['value']):.2f}°，"
          f"J2 {degrees(joints['J2']['value']):.2f}°，"
          f"型材端面中心 ({1000*x:.1f}, {1000*y:.1f}, {1000*z:.1f}) mm")


arm.reset()
report("起点")
for label, targets in [
    ("转肩", {"J1": 50}),
    ("转肘", {"J2": 65}),
    ("双轴返回", {"J1": 30, "J2": 95}),
]:
    arm.mark(label)
    arm.trajectory([(1.2, {joint: radians(angle) for joint, angle in targets.items()})])
    arm.wait(0.5)
    report(label)
