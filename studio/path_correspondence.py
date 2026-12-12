"""Compare joint-linear and TCP-linear geometry on the same frozen two-revolute-arm scene."""
from math import atan2, ceil, copysign, degrees, sin, sqrt
from numbers import Integral

import numpy as np

from .configuration_space import ConfigurationSpace, _stopped
from .planar_motion import PlanarArm


class _Route:
    def __init__(self, receive):
        self.receive = receive
        self.count = 0
        self.last = None
        self.status = dict(complete=False, cancelled=False, ok=False, failure=None,
                           first_blocked=None, reached_xyz=False, reached_q=False)

    def record(self, row, u):
        row["u"] = u
        if row["blocked"] and self.status["first_blocked"] is None:
            self.status["first_blocked"] = self.count
        self.receive(row)
        self.count += 1
        self.last = row

    def finish(self, q_end, xyz_end):
        route, last = self.status, self.last
        if last is None:
            return
        route["reached_xyz"] = bool(np.linalg.norm(np.asarray(last["xyz"]) - xyz_end) <= 2e-8)
        route["reached_q"] = bool(np.max(abs(np.asarray(last["q"]) - q_end)) <= 2e-8)
        if route["failure"] and route["failure"]["code"] == "endpoint_branch":
            route["reached_q"] = False
        route["complete"] = bool(last["u"] == 1 and route["reached_xyz"] and route["reached_q"]
                                 and route["failure"] is None and not route["cancelled"])
        route["ok"] = route["complete"] and route["first_blocked"] is None


def _circle_crossings(origin, direction, center, radius):
    # Chord intersections with the inner/outer reach circles and fixed-joint limit arcs.
    length_sq = direction @ direction
    offset = origin - center
    t = -(offset @ direction) / length_sq
    closest = offset + t * direction
    remaining = radius * radius - closest @ closest
    if remaining < -1e-15:
        return []
    dt = sqrt(max(0., remaining) / length_sq)
    # Tangencies at a given endpoint may solve as u=1-5e-15. The endpoint is
    # already present, and ending at a singularity does not cross a branch.
    return [value for value in (t - dt, t + dt) if 1e-12 < value < 1 - 1e-12]


def _guards(arm, xy_start, direction):
    """Check one interior witness in each interval cut by a reach or joint limit circle."""
    if np.linalg.norm(direction) < 1e-12:
        return []
    bounds = {0., 1.}
    radii = [abs(arm.upper - arm.fore), arm.upper + arm.fore]
    for limit in (arm.low, arm.high):
        elbow_angle = arm.bend + arm.sign * (limit[1] - arm.reference[1])
        radii.append(np.hypot(arm.upper + arm.fore * np.cos(elbow_angle),
                              arm.fore * np.sin(elbow_angle)))
        shoulder_angle = limit[0] - arm.reference[0]
        elbow = arm.upper * np.array([np.cos(shoulder_angle), np.sin(shoulder_angle)])
        bounds.update(_circle_crossings(xy_start, direction, elbow, arm.fore))
    for radius in radii:
        bounds.update(_circle_crossings(xy_start, direction, np.zeros(2), radius))
    bounds = sorted(bounds)
    return sorted(set(bounds[1:-1]) | {(a + b) / 2 for a, b in zip(bounds, bounds[1:])})


def compare_paths(space, start, end, samples=81, *, cancelled=None):
    """Compare the same configurations, in rad and m, without stepping the live simulation.

    Both routes contain uniformly spaced u samples. Contacts are discrete samples; a
    continuous IK branch is independently checked at reach and joint-limit boundaries.
    A failed cartesian route retains its valid prefix. See docs/双轴路径反向对照.md.
    """
    joint, cartesian = [], []
    result = _walk_paths(space, start, end, samples, joint.append, cartesian.append,
                         maximum=10_000, cancelled=cancelled)
    result["joint"] = dict(samples=joint, **result["joint"])
    result["cartesian"] = dict(samples=cartesian, **result["cartesian"])
    return result


def _stations(count, guards):
    """Merge uniform stations with the few sorted geometric witnesses, keeping coincident rows once."""
    guards = iter(guards)
    guard = next(guards, None)
    for i in range(count):
        u = i / (count - 1)
        while guard is not None and guard < u:
            yield guard, False
            guard = next(guards, None)
        if guard == u:
            guard = next(guards, None)
        yield u, True


def _walk_paths(space, start, end, samples, joint_row, cartesian_row, *, maximum, cancelled=None):
    """Send samples to each route's consumer and return endpoint data and final route statuses."""
    if not isinstance(space, ConfigurationSpace):
        raise TypeError("请先冻结现场，传入 ConfigurationSpace 对象")
    if isinstance(samples, bool) or not isinstance(samples, Integral) or not 2 <= samples <= maximum:
        raise ValueError(f"采样数须为 2 至 {maximum:,} 的整数")
    count = int(samples)
    a, b = space._q(start), space._q(end)
    arm = PlanarArm.from_frozen(space._cursor())
    to_arm = [space.names.index(n) for n in arm.names]
    to_space = [arm.names.index(n) for n in space.names]
    start_q = np.asarray(a)[to_arm]
    end_q = np.asarray(b)[to_arm]
    start_xyz = np.asarray(space.point(a)["xyz"])
    end_xyz = np.asarray(space.point(b)["xyz"])
    joint, cartesian = _Route(joint_row), _Route(cartesian_row)
    result = dict(format="armstudio.path-correspondence/v1", names=list(space.names),
                  units={"q": "rad", "xyz": "m", "u": "fraction"}, start=a, end=b,
                  start_xyz=start_xyz.tolist(), end_xyz=end_xyz.tolist(),
                  joint=joint.status, cartesian=cartesian.status)
    for index, row in enumerate(space.line_samples(a, b, count, cancelled)[1]):
        joint.record(row, index / (count - 1))
    joint.status["cancelled"] = joint.count != count
    joint.finish(np.asarray(b), end_xyz)
    if joint.status["cancelled"]:
        cartesian.status["cancelled"] = True
        return result

    xyz_delta = end_xyz - start_xyz
    basis = np.stack((arm.x, arm.y))
    xy_start = basis @ (start_xyz - arm.center)
    direction = basis @ xyz_delta
    stationary = np.linalg.norm(xyz_delta) < 1e-12
    stations = _stations(count, _guards(arm, xy_start, direction))
    bend = arm.bend + arm.sign * (start_q[1] - arm.reference[1])
    side = copysign(1., sin(bend))
    start_solutions, _ = arm.inverse_branches(start_xyz, start_q)
    if not start_solutions:
        raise ValueError("冻结现场的端面与双轴模型不一致，请检查联动或末端设置")
    root_index = 0 if side > 0 else 1
    raw_start = start_solutions[root_index][1]
    start_heading = atan2(xy_start[1], xy_start[0])
    end_bend = arm.bend + arm.sign * (end_q[1] - arm.reference[1])
    same_end_branch = abs(sin(end_bend)) < 1e-12 or side * sin(end_bend) > 0

    def fail(code, message, u, xyz, **details):
        cartesian.status["failure"] = dict(code=code, message=message, u=float(u), xyz=xyz.tolist(),
                                    index=min(count - 1, ceil(u * (count - 1))), **details)

    for u, requested in stations:
        if _stopped(cancelled):
            cartesian.status["cancelled"] = True
            break
        xyz = end_xyz if u == 1. else start_xyz + u * xyz_delta
        if u == 0. or stationary:
            q = start_q.copy()
        else:
            branches, reason = arm.inverse_branches(xyz, start_q)
            if not branches:
                fail("unreachable", reason, u, xyz)
                break
            turn, raw = branches[root_index]
            xy = xy_start + u * direction
            if abs(sin(turn)) < 1e-7 and u < 1.:
                inner = abs(arm.upper - arm.fore)
                closest_t = np.clip(-(xy_start @ direction) / (direction @ direction), 0., 1.)
                crosses_hole = np.linalg.norm(xy_start + closest_t * direction) < inner - 1e-9
                if crosses_hole and abs(np.linalg.norm(xy) - inner) < 1e-8:
                    fail("unreachable", "直线进入两段臂长无法到达的内圈，已在边界停止", u, xyz)
                else:
                    fail("singular", "端面直线经过肘轴伸直或折叠的奇异位置，已停止", u, xyz)
                break
            # Along a straight segment avoiding the center, its polar angle varies by
            # less than half a turn. Use that signed change instead of wrapping each
            # IK sample separately, which can silently jump to another revolution.
            cross = xy_start[0] * xy[1] - xy_start[1] * xy[0]
            change = atan2(cross, xy_start @ xy)
            q = start_q + (raw - raw_start)
            q[0] += change - (atan2(xy[1], xy[0]) - start_heading)
            if np.any(q < arm.low - 1e-9) or np.any(q > arm.high + 1e-9):
                candidates, _ = arm.solutions(xyz, q)
                others = bool(candidates)
                exceeded = []
                for name, value, lo, hi in zip(arm.names, q, arm.low, arm.high):
                    if value < lo - 1e-9 or value > hi + 1e-9:
                        exceeded.append(dict(name=name, q_rad=float(value),
                                             limits_rad=[float(lo), float(hi)]))
                limit = exceeded[0]
                lo, hi = map(degrees, limit["limits_rad"])
                message = (f"{limit['name']} 的连续逆解 {degrees(limit['q_rad']):.2f}° "
                           f"超出限位 [{lo:.2f}°, {hi:.2f}°]")
                if others:
                    message += "，另有不同的逆解或转数，已停止"
                fail("joint_limit", message, u, xyz, exceeded=exceeded, other_solution=others)
                break
            # Only float roundoff at a legal boundary is removed.
            q = np.clip(q, arm.low, arm.high)
        if u == 1. and same_end_branch and np.max(abs(q - end_q)) < 1e-7:
            # acos loses angular precision near a folded/extended endpoint. Its
            # exact provided joint values are already known to give this world point.
            q = end_q.copy()
        if requested:
            row = space.point(q[to_space])
            if np.linalg.norm(xyz - row["xyz"]) > 2e-8:
                fail("model_mismatch", "冻结模型的正解与端面直线不符，已停止", u, xyz)
                break
            cartesian.record(row, u)
        if u == 0. and not stationary and abs(sin(bend)) < 1e-7:
            fail("singular", "起点的肘轴伸直或折叠，无法从起姿确定连续逆解分支", u, xyz)
            break
        if u == 1. and (not same_end_branch or np.max(abs(q - end_q)) > 2e-8):
            fail("endpoint_branch", "端面已到达，起点分支的关节角与指定终点的分支或转数不同", u, xyz)
    cartesian.finish(np.asarray(b), end_xyz)
    return result
