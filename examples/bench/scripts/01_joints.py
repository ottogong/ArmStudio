"""单关节给定，再在同一时段驱动两个关节。单位为 rad。"""
arm.reset()
arm.set_target("elbow", -0.28)
arm.wait(0.75)
print("肘关节反馈", arm.joints()["elbow"])
arm.set_target("shoulder", -0.30)
arm.set_target("elbow", 0.35)
arm.wait(0.85)
print("末端位姿", arm.pose())
