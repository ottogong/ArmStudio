"""同一个世界点转两种工具朝向。目标四元数使用 w, x, y, z。"""
from math import cos, radians, sin

arm.reset()
xyz = arm.pose()["pos"]
for angle in (40, -40):
    half = radians(angle) / 2
    quat = [cos(half), 0., sin(half), 0.]
    result = arm.plan_pose(xyz, quat, duration=1.2)
    print(f"绕世界 Y 轴 {angle:+d}°", result["reason"],
          f"逆解误差 {result['error_m']*1000:.3f} mm / {result['error_rad']:.5f} rad")
    if not result["ok"]:
        break
    arm.trajectory(result["points"])
    arm.wait(.25)
    print("实际末端反馈", arm.pose())
