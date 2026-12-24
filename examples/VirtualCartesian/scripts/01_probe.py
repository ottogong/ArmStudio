"""仿真探头访问四个网格点。仅使用工程中的物理模型，所有坐标均为米。"""
arm.reset()
for point in ((.05, .055), (.25, .055), (.25, .165), (.05, .165)):
    arm.set_target("Z", .065)
    arm.wait(.3)
    for axis, value in zip(("X", "Y"), point):
        arm.set_target(axis, value)
    arm.wait(.55)
    arm.set_target("Z", .01)
    arm.wait(.3)
    print("测头坐标 (mm)", [round(q * 1000, 2) for q in arm.pose()["pos"]])
