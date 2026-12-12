"""路点时间为相对起点的仿真秒，段间使用三次插值。"""
arm.reset()
arm.trajectory([
    (0.8, {"shoulder": -0.36, "elbow": 0.35}),
    (1.7, {"shoulder": -0.16, "elbow": -0.27}),
    (2.6, {"shoulder": 0, "elbow": 0}),
])
arm.wait(0.25)
print("最终关节反馈", arm.joints())
