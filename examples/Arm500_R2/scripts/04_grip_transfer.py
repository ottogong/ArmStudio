"""R2 默认台面：两指从侧面夹住 50 mm 方块，沿 +Y 水平输送，再松开退回。"""
from math import acos, atan2, dist


def aligned_pose(x, y):
    """300 + 300 mm 锁紧档，夹爪开合轴始终平行世界 X。"""
    dy = y + .150  # 肩轴在 (0, -0.150) m
    cosine = (x*x + dy*dy - .18) / .18
    if abs(cosine) > 1:
        raise ValueError("目标超过两段臂长")
    elbow = acos(cosine)
    shoulder = atan2(dy, x) - elbow/2
    return dict(J1=shoulder, J2=elbow, J3=-shoulder-elbow)


def cube_pads():
    return {g for c in arm.contacts() if "cube" in (c["a"], c["b"])
            for g in (c["a"], c["b"]) if g in ("left_pad", "right_pad")}


arm.reset()
arm.wait(.20)
# 使用项目的仿真状态定位。默认方块棱与世界 X/Y 对齐。
start = arm.state()["objects"]["cube"]
x, y = start[:2]
jaw = arm.joints()["jaw"]
print("张开并从侧面进入")
arm.trajectory([(.85, dict(aligned_pose(x, y+.072), jaw=jaw["maximum"]))])
arm.trajectory([(1.25, aligned_pose(x, y))])
arm.wait(.30)

print("合爪")
arm.trajectory([(.50, {"jaw": jaw["minimum"]})])
arm.wait(.40)
if len(cube_pads()) != 2:
    raise RuntimeError("合爪后未检出两侧指垫与方块同时接触，请检查方块朝向和进场间隙")

print("水平夹运")
arm.trajectory([(1.70, aligned_pose(x, y+.055))])
arm.wait(.30)
carried = arm.state()["objects"]["cube"]
if len(cube_pads()) != 2 or carried[1]-start[1] < .045:
    raise RuntimeError("未达到双侧接触及至少 45 mm 的输送条件")

print("张开释放")
arm.trajectory([(.45, {"jaw": jaw["maximum"]})])
released = arm.state()["objects"]["cube"]
if cube_pads():
    raise RuntimeError("张开后指垫仍接触方块")

print("退开")
arm.trajectory([(1.15, aligned_pose(x, y+.130))])
arm.wait(.30)
end = arm.state()["objects"]["cube"]
drift = dist(released[:2], end[:2])
print(f"方块沿 +Y 运送 {(carried[1]-start[1])*1000:.2f} mm，退爪期间漂移 {drift*1000:.3f} mm")
if cube_pads() or drift > .001:
    raise RuntimeError("退开期间方块跟随或指垫重新接触")
