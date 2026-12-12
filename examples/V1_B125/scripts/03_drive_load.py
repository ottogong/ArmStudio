"""用一次去程与反向制动检查 B125 的仿真力矩、机械功和输出限幅。"""
arm.reset()
arm.set_target("J1", 0.56)
arm.wait(0.20)
for target in (-0.28, 0.0):
    arm.set_target("J1", target)
    arm.wait(0.35)
    state = arm.joints()["J1"]
    drive = state["drive"]
    print(f"反馈 {state['value']:.4f} rad，关节输出 {drive['joint_effort']:.3f} N·m，"
          f"机械功率 {drive['power_w']:.3f} W")

print(f"复位后峰值 {drive['peak_abs_effort']:.3f} N·m，触限 {drive['limit_seconds']:.3f} s，"
      f"正功 {drive['positive_work_j']:.4f} J，负功 {drive['negative_work_j']:.4f} J")
