"""Bounded local tool pose IK at a frozen configuration. Public quaternion order is wxyz."""
from copy import copy
from math import atan2, degrees, isfinite

import mujoco as mj
import numpy as np

from .collision_planning import FrozenScene, plan
from .site_jacobian import SiteJacobian


def _positive(value, label):
    if isinstance(value, (bool, np.bool_)) or not isinstance(value, (int, float, np.integer, np.floating)):
        raise ValueError(f"{label}须为正的有限数")
    if not isfinite(value) or value <= 0:
        raise ValueError(f"{label}须为正的有限数")
    return float(value)


def _vector(values, n, label):
    values = np.asarray(values)
    if values.shape != (n,) or values.dtype.kind not in "iuf" or not np.isfinite(values).all():
        raise ValueError(f"{label}需要 {n} 个有限实数")
    return values.astype(float)


def _goal(xyz, quat, position_tolerance, angle_tolerance):
    position = _vector(xyz, 3, "世界位置（m）")
    target = _vector(quat, 4, "世界四元数（w,x,y,z）")
    magnitude = np.max(abs(target))
    if magnitude == 0:
        raise ValueError("目标四元数不能为零")
    target /= magnitude
    target /= np.linalg.norm(target)
    # A canonical input sign also makes the exact half-turn case reproducible.
    if target[np.flatnonzero(target)[0]] < 0:
        target *= -1
    return (position, target, _positive(position_tolerance, "位置容差"),
            _positive(angle_tolerance, "角度容差"))


def _error(goal, target, achieved):
    actual = np.asarray(achieved["quat"])
    relative = np.empty(4)
    mj.mju_mulQuat(relative, target, actual * [1., -1., -1., -1.])
    if relative[0] < 0:
        relative *= -1
    n = np.linalg.norm(relative[1:])
    angle = 2 * atan2(n, relative[0])
    angular = relative[1:] * (angle/n if n else 2.)
    translation = goal - achieved["pos"]
    return np.r_[translation, angular], float(np.linalg.norm(translation)), angle


def _result(code, reason, achieved, error_m, error_rad, targets=None):
    return dict(ok=code == "solved", code=code, reason=reason, achieved=achieved,
                error_m=error_m, error_rad=error_rad, targets=targets or {})


def solve_pose(scene, xyz, quat, *, position_tolerance=.0005, angle_tolerance=.01, cancelled=None):
    """Return one feasible kinematic endpoint; path clearance is checked separately by plan()."""
    goal, target, ptol, atol = _goal(xyz, quat, position_tolerance, angle_tolerance)
    diff = SiteJacobian(scene, orientation=True)
    moving = diff.moving
    span = (scene.high - scene.low)[moving]
    step = np.minimum(span, [.32 if diff.joints[i].kind == "hinge" else .026 for i in moving])
    # Ratios weight both residuals as fractions of their respective tolerances. Capping the
    # ratio only conditions the search; the two acceptance tests always use the requested units.
    rotation_scale = np.exp(np.clip(np.log(ptol) - np.log(atol), -16., 16.))
    weights = np.repeat([1., rotation_scale], 3)
    best = None
    best_cost = float("inf")
    evaluations = 0

    def evaluate(q):
        nonlocal evaluations, best, best_cost
        p = scene.pose(q)
        orientation = np.empty(4)
        mj.mju_mat2Quat(orientation, scene.data.site_xmat[scene.tip])
        current = dict(pos=p, quat=orientation.tolist())
        error, distance, angle = _error(goal, target, current)
        weighted = error * weights
        cost = np.linalg.norm(weighted)
        legal = not scene.exceeded_follower() and np.all((q >= scene.low) & (q <= scene.high))
        if best is None or legal and cost < best_cost:
            best = _result("ik_failed", "", current, distance, angle)
            if legal:
                best_cost = cost
        evaluations += 1
        return weighted, cost, legal, distance <= ptol and angle <= atol, current, distance, angle

    def finish(result):
        result.update(evaluations=evaluations, independent=[scene.names[i] for i in moving])
        return result

    evaluate(scene.start)
    rng = np.random.default_rng(353)
    starts = [scene.start.copy()]
    if moving:
        nearby = .12 * span * np.where(np.arange(len(moving)) % 2, -1., 1.)
        for delta in (nearby, -nearby):
            q = scene.start.copy()
            q[moving] += delta
            starts.append(q)
        for _ in range(6):
            q = scene.start.copy()
            q[moving] = scene.low[moving] + rng.random(len(moving)) * span
            starts.append(q)
    for initial in starts:
        q = np.clip(initial, scene.low, scene.high)
        for _ in range(64):
            if cancelled and cancelled():
                best.update(code="cancelled", reason="已中止末端位姿逆解")
                return finish(best)
            residual, cost, legal, reached, pose, distance, angle = evaluate(q)
            if legal and reached:
                return finish(_result("solved", "末端位置和朝向均满足容差", pose, distance, angle,
                                      dict(zip(scene.names, q.tolist()))))
            if not moving:
                break
            J = weights[:, None] * diff.matrix() * step
            U, s, Vh = np.linalg.svd(J, full_matrices=False)
            damping = max(1e-8, float(s[0]) * 1e-3)
            direction = Vh.T @ ((s / (s*s + damping*damping)) * (U.T @ residual))
            length = np.max(abs(direction))
            if length < 1e-9:
                break
            direction *= step / max(1., length)
            for fraction in (1., .5, .25, .125, .0625, .03125):
                candidate = q.copy()
                candidate[moving] = np.clip(q[moving] + fraction*direction, scene.low[moving], scene.high[moving])
                _, next_cost, valid, reached, pose, distance, angle = evaluate(candidate)
                if valid and reached:
                    return finish(_result("solved", "末端位置和朝向均满足容差", pose, distance, angle,
                                          dict(zip(scene.names, candidate.tolist()))))
                if valid and next_cost < cost - 2e-14:
                    q = candidate
                    break
            else:
                break
    dofs = len(moving)
    detail = f"末端受 {dofs} 个独立轴影响" if dofs else "所选轴无法改变末端位姿"
    best["reason"] = (f"{detail}。在限位及局部搜索范围内未同时达到容差。"
                      f"同一候选的位置误差 {best['error_m']*1000:.3g} mm，角误差 {degrees(best['error_rad']):.3g}°")
    return finish(best)


def _tip_drivers(engine):
    m = engine.model
    needed = {j for b in engine._bodies for j in range(m.body_jntadr[b], m.body_jntadr[b] + m.body_jntnum[b])}
    coupling = {int(m.eq_obj1id[i]): int(m.eq_obj2id[i]) for i in range(m.neq)
                if engine.data.eq_active[i] and m.eq_type[i] == mj.mjtEq.mjEQ_JOINT}
    pending = list(needed)
    while pending:
        src = coupling.get(pending.pop(), -1)
        if src >= 0 and src not in needed:
            needed.add(src)
            pending.append(src)
    return [name for name, j in engine._joints.items()
            if j.actuator is not None and j.index in needed and j.index not in coupling]


def plan_pose(session, xyz, quat, duration=1.5, position_tolerance=.0005, angle_tolerance=.01):
    duration = _positive(duration, "持续时间")
    names = _tip_drivers(session.engine)
    if not names:
        goal, target, ptol, atol = _goal(xyz, quat, position_tolerance, angle_tolerance)
        achieved = session.pose()
        _, distance, angle = _error(goal, target, achieved)
        reached = distance <= ptol and angle <= atol
        result = _result("solved" if reached else "ik_failed",
                         "当前位置和朝向已满足容差" if reached else "末端没有独立驱动轴，无法到达指定位姿",
                         achieved, distance, angle)
        return dict(result, points=[], independent=[], path_checks=0, evaluations=1)
    scene = FrozenScene(session, names)
    result = solve_pose(scene, xyz, quat, position_tolerance=position_tolerance, angle_tolerance=angle_tolerance)
    result.update(points=[], path_checks=0)
    if result["ok"]:
        route = plan(scene, result["targets"], search=False)
        result["path_checks"] = route.checks
        # Session.schedule starts interpolation at the previous servo targets. While moving,
        # these can differ from measured qpos; check that second geometric segment as well.
        command_start = scene.start_ctrl[[scene.joints[n].actuator for n in names]]
        if route.ok and not np.allclose(command_start, scene.start, rtol=0, atol=1e-10):
            command_scene = copy(scene)
            command_scene.start = command_start
            route = plan(command_scene, result["targets"], search=False)
            result["path_checks"] += route.checks
            if not route.ok:
                route.message = "从当前伺服目标插值的轨迹未通过检查。" + route.message
        if route.ok:
            result["points"] = [(duration, result["targets"].copy())]
        else:
            result.update(ok=False, code=route.code, reason=route.message, targets={})
    return result
