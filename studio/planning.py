"""受关节限位约束的末端位置规划。距离为米，角度为弧度。"""
from math import isfinite

import numpy as np


def plan_position(engine, xyz, duration=1.5, tolerance=0.0005):
    """在当前构型附近求解位置 IK，返回可提交给 Session.trajectory 的路点。"""
    goal = np.asarray(xyz, dtype=float)
    if goal.shape != (3,) or not np.isfinite(goal).all():
        raise ValueError("目标必须是三个有限的世界坐标，单位 m")
    if not isfinite(duration) or duration <= 0 or not isfinite(tolerance) or tolerance <= 0:
        raise ValueError("持续时间和容差必须为正的有限数")
    joints = engine.state()["joints"]
    names = [name for name in engine.tip_chain if joints[name]["target"] is not None]
    seed = np.array([joints[n]["value"] for n in names])
    low = np.array([joints[n]["minimum"] for n in names])
    high = np.array([joints[n]["maximum"] for n in names])
    zone = getattr(engine, "dead_zone", None)
    if zone is not None:
        from .planar_motion import PlanarArm
        arm = PlanarArm(engine)
        axes = [names.index(n) for n in zone.names]
        low[axes], high[axes] = zone.low, zone.high
        command = np.array([joints[n]["target"] for n in zone.names])

    def position(q):
        return np.asarray(engine.forward(dict(zip(names, q)))["pos"])

    def result(ok, reason, residual, q):
        if ok and zone is not None:
            # 和拖动预览一样，先查反馈到现有命令，再查命令到新目标。
            poses = (seed[axes], command, q[axes])
            for i, angles in enumerate(poses):
                point = arm.point(angles[:2])
                issue = zone.hit(point, angles)
                if not issue and i:
                    prev = poses[i-1][:2]
                    if zone.crossing_fraction(arm, prev, angles[:2], arm.point(prev), point) is not None:
                        issue = "路径穿过圆形死区"
                if issue:
                    ok, reason = False, issue
                    break
        targets = dict(zip(names, q.tolist())) if ok else {}
        return dict(ok=ok, reason=reason, error_m=float(residual), targets=targets,
                    points=[(duration, targets)] if targets else [])

    best = np.linalg.norm(goal - position(seed))
    if best <= tolerance:
        return result(True, "当前位置已在容差内", best, np.clip(seed, low, high))
    if not names:
        return result(False, "末端父链中没有可独立驱动的关节", best, seed)
    # 直臂构型的径向位置雅可比会失秩，用少量确定性种子尝试离开奇异构型。
    scale = np.array([.18 if joints[n]["kind"] == "hinge" else .015 for n in names])
    alternate = np.where(np.arange(len(names)) % 2, -1, 1)
    for initial in (seed, seed + alternate * scale, seed - alternate * scale):
        q = np.clip(initial, low, high)
        for _ in range(90):
            current = position(q)
            delta = goal - current
            residual = np.linalg.norm(delta)
            best = min(best, residual)
            if residual <= tolerance:
                return result(True, "末端位置满足容差", residual, q)
            eps = 1e-5
            jac = np.empty((3, len(names)))
            for i in range(len(names)):
                sample = q.copy()
                sample[i] = min(q[i] + eps, high[i])
                if sample[i] == q[i]:
                    sample[i] = max(low[i], q[i] - eps)
                step = sample[i] - q[i]
                jac[:, i] = (position(sample) - current) / step if step else 0
            scaled = jac * scale
            dq = scale * (scaled.T @ np.linalg.solve(scaled @ scaled.T + np.eye(3)*1e-7, delta))
            dq /= max(1, np.max(np.abs(dq) / scale))
            for fraction in (1, .5, .25, .125, .0625):
                trial = np.clip(q + fraction*dq, low, high)
                if np.linalg.norm(goal - position(trial)) < residual - 1e-10:
                    q = trial
                    break
            else:
                break
    return result(False, f"关节限位内的局部位置求解未收敛，最小残差 {best*1000:.2f} mm。请检查目标高度、臂展与初始姿态。", best, seed)
