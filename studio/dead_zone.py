"""水平双轴臂与可选同心腕轴的会话约束。脚本用毫米和度，内部用米和弧度。"""
from dataclasses import dataclass
from math import cos, degrees, hypot, pi, radians, sin, tau

import numpy as np

from .viewport_rects import _number, _vector


_ANGLE_EPS = 1e-9  # 与双轴逆解的限位比较一致


@dataclass(frozen=True)
class DeadZone:
    center: tuple[float, float]
    radius: float
    names: tuple[str, ...]
    low: tuple[float, ...]
    high: tuple[float, ...]
    clipped: tuple[str, ...]
    _center_mm: tuple[float, float] | None
    _angles_deg: tuple[tuple[float, float] | None, ...]

    @classmethod
    def make(cls, arm, radius=0, *, center=None, j1=None, j2=None, j3=None):
        """以未收窄的 PlanarArm 为基准，重复设置时重新计算交集。"""
        if hypot(*arm.normal[:2]) > 1e-7:
            raise ValueError("自定义死区需要平行于世界 XY 的双轴运动平面")
        radius = _number(radius, "radius")
        if radius < 0:
            raise ValueError("死区半径 radius 不能为负数")
        if center is None:
            xy = tuple(map(float, arm.center[:2]))
        else:
            center = _vector(center, 2, "center")
            xy = tuple(v / 1000 for v in center)

        if j3 is not None and len(arm.angle_limits) < 3:
            raise ValueError("j3 需要末端运动链上的第三根主动转轴")
        names, model_low, model_high = zip(*arm.angle_limits)
        low, high = list(map(float, model_low)), list(map(float, model_high))
        clipped = []
        angles = tuple(None if pair is None else _vector(pair, 2, f"j{i+1}")
                       for i, pair in enumerate((j1, j2, j3)))
        for i, limits in enumerate(angles):
            if limits is None:
                continue
            name = names[i]
            lo, hi = map(radians, limits)
            if lo >= hi:
                raise ValueError(f"{name} 的最小角必须小于最大角")
            if lo < low[i] - _ANGLE_EPS or hi > high[i] + _ANGLE_EPS:
                clipped.append(name)
            low[i], high[i] = max(lo, low[i]), min(hi, high[i])
            if high[i] - low[i] <= _ANGLE_EPS:
                raise ValueError(f"{name} 的角度范围与模型限位没有有效交集")
        return cls(xy, radius / 1000, names, tuple(low), tuple(high),
                   tuple(clipped), center, angles)

    def rebind(self, arm):
        """基座移动或模型限位改变后，按原始输入重算，显式世界圆心保持固定。"""
        j1, j2, j3 = self._angles_deg
        return self.make(arm, self.radius * 1000, center=self._center_mm, j1=j1, j2=j2, j3=j3)

    def as_dict(self):
        def limits(i):
            return tuple(round(degrees(q), 9) for q in (self.low[i], self.high[i]))

        return dict(center=tuple(v * 1000 for v in self.center), radius=self.radius * 1000,
                    j1=limits(0), j2=limits(1), j3=limits(2) if len(self.names) == 3 else None,
                    clipped=list(self.clipped))

    @property
    def _inner(self):
        """圆周本身允许到达。给投影和三角计算留至多 1 纳米的误差。"""
        return self.radius - min(1e-9, self.radius * 1e-6)

    def contains(self, xyz):
        x, y = self.center
        return hypot(xyz[0] - x, xyz[1] - y) < self._inner

    def hit(self, xyz, q):
        if self.contains(xyz):
            return "圆形死区"
        for i, name in enumerate(self.names):
            if not self.low[i] - _ANGLE_EPS <= q[i] <= self.high[i] + _ANGLE_EPS:
                return f"死区 · {name} 超出 {degrees(self.low[i]):g}°～{degrees(self.high[i]):g}°"
        return None

    def crossing_fraction(self, arm, q0, q1, a, b):
        """返回禁入圆内的插补比例，以便试算与显示共用同一个受阻构型。"""
        if not self.radius:
            return None
        dq = q1 - q0
        turn = arm.sign * dq[1]
        if self.center == tuple(arm.center[:2]):
            # 到肩轴的半径只由肘角决定。两端在圈外时，只有跨过完全折叠才需检查。
            if not turn:
                return None
            angle = arm.bend + arm.sign * (q0[1] - arm.reference[1])
            step = (pi - angle) % tau if turn > 0 else (angle - pi) % tau
            if step < abs(turn):
                p = arm.point(q0 + (step / abs(turn)) * dq)
                if self.contains(p):
                    return step / abs(turn)
            return None

        # 两段旋转向量在单位插值区间的二阶导数上界。直弦最多偏离真实路径 M/8。
        error = (arm.upper * dq[0]**2 + arm.fore * (dq[0] + turn)**2) / 8
        # 固定肘轴沿圈走时弦始终割圆。用反三角不等式证明整段在圈外，
        # 扣除肘轴可能移动的全部弧长，不把微小的 J1 变化近似为零。
        gap = arm.fore * abs(arm.normal[2]) - self._inner - arm.upper * abs(dq[0])
        if gap >= 0:
            angle = q0[0] - arm.reference[0]
            elbow = arm.center + arm.upper * (cos(angle) * arm.x + sin(angle) * arm.y)
            if hypot(elbow[0] - self.center[0], elbow[1] - self.center[1]) <= gap:
                return None
        return self._arc_hit(arm, q0, q1, a, b, error, 18)

    def _arc_hit(self, arm, q0, q1, a, b, error, depth):
        dx, dy = b[0] - a[0], b[1] - a[1]
        x, y = self.center[0] - a[0], self.center[1] - a[1]
        length2 = dx*dx + dy*dy
        t = min(1., max(0., (x*dx + y*dy) / length2)) if length2 else .5
        if hypot(x - t*dx, y - t*dy) >= self._inner + error:
            return None
        # 弦的最近点只提供试探参数，必须用正运动学确认，避免擦边误报。
        if 0 < t < 1:
            p = arm.point(q0 + t * (q1 - q0))
            if self.contains(p):
                return t
        if not depth or error <= 1e-15:
            return None
        mid = (q0 + q1) * .5
        p = arm.point(mid)
        if self.contains(p):
            return .5
        left = self._arc_hit(arm, q0, mid, a, p, error / 4, depth - 1)
        if left is not None:
            return left / 2
        right = self._arc_hit(arm, mid, q1, p, b, error / 4, depth - 1)
        return None if right is None else .5 + right / 2
