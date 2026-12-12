"""Arm500 R2 示例。闭合空爪，用左指背沿 -X 推动一块 50 mm 方块。"""
from math import acos, atan2, hypot


def at_xy(x, y):
    # R2 肩中心在 (0, -0.15)，两杆各 0.30 m，正肘解。保持手腕世界方向为零。
    dx, dy = x, y + 0.150
    elbow = acos((dx*dx + dy*dy - 2*0.30**2) / (2*0.30**2))
    shoulder = atan2(dy, dx) - elbow / 2
    return {"J1": shoulder, "J2": elbow, "J3": -shoulder-elbow}


arm.reset()
start = arm.state()["objects"]["cube"]
arm.trajectory([(1., dict(at_xy(.142, .190), jaw=0.))])
arm.trajectory([(1., at_xy(.135, .135))])
arm.trajectory([(.65, at_xy(.125, .135))])
arm.trajectory([(1.3, at_xy(.078, .135))])
contact = any({c["a"], c["b"]} == {"cube", "left_pad"} for c in arm.contacts())
arm.trajectory([(.6, at_xy(.138, .135))])
arm.trajectory([(.5, {"jaw": .008})])
arm.wait(.35)
end = arm.state()["objects"]["cube"]
shift = hypot(start[0]-end[0],start[1]-end[1])
print(f"推程末检测到左指背接触：{contact}；方块水平位移 {shift*1000:.2f} mm。")
for name in ("jaw", "jaw_follower"):
    print(name, "复位后单侧位移", round(arm.joints()[name]["value"]*1000, 3), "mm")
if shift <= .010 or not contact:
    raise RuntimeError("推块未达示例预期，请核对模型、方块起点与接触记录。")
