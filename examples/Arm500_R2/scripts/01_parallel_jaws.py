"""R2 空爪开合。单侧位移 q 用 m 表示，名义开口为 46 mm + 2q。"""
arm.reset()
arm.trajectory([(0.75, {"jaw": 0.001})])
arm.wait(0.35)
for joint in ("jaw", "jaw_follower"):
    print(joint, "单侧位移", round(arm.joints()[joint]["value"] * 1000, 3), "mm")
arm.trajectory([(0.75, {"jaw": 0.008})])
arm.wait(0.35)
print("已返回 62 mm 张口")
