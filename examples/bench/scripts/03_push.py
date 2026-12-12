"""肩轴带动末端推面扫过方块侧面，记录动力学反馈。"""
from math import dist

arm.reset()
arm.wait(0.2)
before = arm.state()["objects"]["cube"]
arm.trajectory([(1.1, {"shoulder": 0.45, "elbow": 0})])
arm.wait(0.3)
after = arm.state()["objects"]["cube"]
print(f"方块水平位移 {1000 * dist(before[:2], after[:2]):.1f} mm")
contacts = arm.contacts()
pairs = sorted({tuple(sorted((c["a"], c["b"]))) for c in contacts})
print("结束时的接触对", "、".join(f"{a} ↔ {b}" for a, b in pairs))
