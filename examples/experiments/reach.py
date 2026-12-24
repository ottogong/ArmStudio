"""V2 双轴裸臂。测试约束逆解的命中率，额外记录执行后的实际末端误差。"""
import math
import random


def generate(case):
    # 对圆盘面积均匀采样。底座位于 (0, -0.15)，末端平面高度 0.12 m。
    angle = random.uniform(-math.pi, math.pi)
    radius = float(case.params.get("radius", .60))
    if not 0 < radius <= 2:
        raise ValueError("radius 须在 (0, 2] m 内")
    r = radius * math.sqrt(random.random())
    return {"target": [r * math.cos(angle), r * math.sin(angle) - .15, .12]}


def run(arm, case):
    target = case.inputs["target"]
    plan = arm.plan_position(target, duration=1.5, tolerance=.0005)
    output = {"found": plan["ok"], "targets": plan["targets"], "error_mm": 1000 * plan["error_m"]}
    if plan["ok"]:
        arm.trajectory(plan["points"])
        arm.wait(.4)
        tip = arm.pose()["pos"]
        case.record({"tip": tip})
        output["actual_mm"] = 1000 * math.dist(target, tip)
    return output


def evaluate(arm, case):
    x, y, _ = case.inputs["target"]
    ok = case.output["found"]
    result = {"success": ok, "reason": "" if ok else "逆解未收敛至 0.5 mm",
              "target_x": x, "target_y": y, "error_mm": case.output["error_mm"]}
    if ok:
        result["actual_mm"] = case.output["actual_mm"]
    return result


if __name__ == "__main__":
    from _demo import demo
    demo(__file__, "V2 随机目标逆解", project="V2_J1_J2", parameters={"radius": [.45, .65]})
