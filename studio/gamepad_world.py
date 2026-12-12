"""世界坐标 TCP 速度点动。仅在当前构型附近计算有界位置增量。"""
from dataclasses import dataclass
from math import isfinite

import numpy as np

from .gamepad_exchange import AXES


@dataclass(frozen=True)
class WorldMapping:
    xyz: tuple = ("LX", "LY", "RT-LT")
    speed: float = .035
    jaw_axis: str = "RY"
    jaw_joint: str = ""
    jaw_rate: float = .012

    def validate(self, joints):
        used = tuple(self.xyz) + ((self.jaw_axis,) if self.jaw_joint else ())
        if len(self.xyz) != 3 or len(set(used)) != len(used) or not set(used) <= set(AXES):
            raise ValueError("世界 X、Y、Z 和夹爪需要各自独立的输入轴")
        if not isfinite(self.speed) or not .001 <= self.speed <= .15:
            raise ValueError("末端速率应在 0.001–0.15 m/s")
        if self.jaw_joint and (self.jaw_joint not in joints or joints[self.jaw_joint]["target"] is None
                               or not isfinite(self.jaw_rate) or self.jaw_rate <= 0):
            raise ValueError("请检查独立夹爪的关节与速率")


class WorldJog:
    max_step = .002  # m of requested translation per sample

    def __init__(self, engine, mapping, joints):
        mapping.validate(joints)
        self.engine, self.mapping = engine, mapping
        self.names = [n for n in engine.tip_chain if joints[n]["target"] is not None and n != mapping.jaw_joint]
        if not self.names:
            raise ValueError("TCP 父链缺少可独立驱动的位置关节")
        self.lower = np.array([joints[n]["minimum"] for n in self.names])
        self.upper = np.array([joints[n]["maximum"] for n in self.names])
        hinge = np.array([joints[n]["kind"] == "hinge" for n in self.names])
        self.scale = np.where(hinge, .18, .015)
        self.rates = np.where(hinge, 1.5, .08)  # rad/s or m/s
        self.eps = np.where(hinge, 1e-5, 1e-6)
        q = np.array([joints[n]["value"] for n in self.names])
        # 平面机构本身只有二维位置自由度。与本机构其他近邻构型比较，识别直臂等额外失秩。
        probes = (q, q + self.scale, q - self.scale, q + self.scale * (-1.)**np.arange(len(q)))
        self.normal_rank = max(self._rank(self._jacobian(np.clip(p, self.lower, self.upper))) for p in probes)
        if not self.normal_rank:
            raise ValueError("当前 TCP 的位置不受这些驱动关节控制")

    def _pos(self, q):
        return np.array(self.engine.forward(dict(zip(self.names, q)))["pos"])

    def _jacobian(self, q):
        # 使用已有世界坐标 FK，同时涵盖关节参考零位、联动关节和旋转的模型底座。
        jac = np.empty((3, len(q)))
        for i, eps in enumerate(self.eps):
            plus, minus = q.copy(), q.copy()
            plus[i] += eps
            minus[i] -= eps
            jac[:, i] = (self._pos(plus) - self._pos(minus)) / (2 * eps)
        return jac * self.scale

    @staticmethod
    def _rank(jac):
        values = np.linalg.svd(jac, compute_uv=False)
        return int(np.count_nonzero(values > max(1e-8, values[0] * .002)))

    def targets(self, axes, dt, joints, moving):
        vector = np.array([axes[a] for a in self.mapping.xyz])
        length = np.linalg.norm(vector)
        if not length or dt <= 0:
            return {}
        delta = vector * min(self.mapping.speed * dt / max(1., length), self.max_step / length)
        actual = np.array([joints[n]["value"] for n in self.names])
        seed = np.clip([joints[n]["target"] if n in moving else joints[n]["value"] for n in self.names],
                       self.lower, self.upper)
        origin = self._pos(seed)
        if (np.linalg.norm(origin - self._pos(actual)) > .012
                or np.any(np.abs(seed - actual) > self.scale)):
            raise ValueError("TCP 或关节反馈落后于点动目标，请检查接触和驱动")
        jac = self._jacobian(seed)
        if self._rank(jac) < self.normal_rank or self._rank(self._jacobian(actual)) < self.normal_rank:
            raise ValueError("当前构型接近奇异点，请先用关节点动调整姿态")
        increment, *_ = np.linalg.lstsq(jac, delta, rcond=.002)
        if np.linalg.norm(jac @ increment - delta) > .025 * np.linalg.norm(delta):
            raise ValueError("当前机构无法沿该世界方向平移，请检查所选轴与 TCP")
        dq = increment * self.scale
        fraction = 1. / max(1., np.max(np.abs(dq) / (self.rates * min(.04, dt))))
        # 成比例缩短整步，避免某关节单独裁剪后 TCP 偏向另一个方向。
        for qi, change, lo, hi in zip(seed, dq, self.lower, self.upper):
            if abs(change) > 1e-12:
                remaining = (hi - qi) if change > 0 else (lo - qi)
                fraction = min(fraction, remaining / change)
        if fraction < 1e-5:
            raise ValueError("该世界方向已触及关节限位")
        for _ in range(5):
            q = np.clip(seed + fraction * dq, self.lower, self.upper)
            moved = self._pos(q) - origin
            distance = np.linalg.norm(moved)
            if distance > self.max_step * (1. + 1e-9):
                fraction *= .999 * self.max_step / distance
                continue
            if np.linalg.norm(moved - fraction * delta) <= max(1e-9, .035 * fraction * np.linalg.norm(delta)):
                return {n: float(goal) for n, goal, start in zip(self.names, q, seed) if abs(goal - start) > 1e-12}
            fraction *= .5
        raise ValueError("局部逆运动学无法保持请求方向，请先调整构型")
