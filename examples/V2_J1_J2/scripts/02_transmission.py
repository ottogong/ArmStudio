"""勾选「脚本 → 按指令推进仿真」，比较裸臂在三种 J1 传动设置下的反馈。"""
from math import degrees, radians


original = arm.transmission()
if original["payload_kg"] != 0:
    raise ValueError("此例程用于裸臂。请在「模型 → V2 传动与负载」中将端面附加质量设为 0 g 再运行。")

# 每行都明确指定两项，以便低力矩组采用基准限速。其他传动参数沿用当前设置。
for label, speed_deg_s, torque_nm in [
    ("裸臂基准", 80, 1.10),
    ("仅降低 J1 输出限速", 18, 1.10),
    ("仅降低 J1 输出限矩", 80, 0.45),
]:
    arm.transmission({"enabled": True, "payload_kg": 0.0,
                      "J1": {"speed_rad_s": radians(speed_deg_s), "torque_nm": torque_nm}})
    arm.mark(label)
    arm.set_target("J1", radians(55))
    for i in range(80):
        if i == 50:
            arm.set_target("J1", radians(30))
        arm.wait(.02)
        state = arm.state()
        joint = state["joints"]["J1"]
        drive = joint["drive"]
        arm.measure("肩轴位置", degrees(joint["value"]), "deg")
        arm.measure("齿隙偏移", degrees(drive["lost_angle"]), "deg")
        arm.measure("小轮相位变化", degrees(drive["pinion_delta"]), "deg")
        arm.measure("肩轴实际力矩", drive["joint_effort"], "N·m")
        if i == 9:
            print(f'{label} · {state["time"]:.2f} s 时 J1 为 {degrees(joint["value"]):.3f}°，'
                  f'峰值 {drive["peak_abs_effort"]:.3f} N·m')
    print(f'  回程至 {state["time"]:.2f} s，触限累计 {drive["limit_seconds"]:.3f} s')

arm.transmission(original)
print("已恢复试验前的传动参数和初始姿态。")
