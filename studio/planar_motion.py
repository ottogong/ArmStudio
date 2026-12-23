"""从编译后关节轴线构造双旋转关节工作平面，单位 m / rad。"""
from dataclasses import dataclass
from math import acos, atan2, ceil, cos, floor, pi, radians, sin, tau

import numpy as np

from .collision_planning import FrozenScene


@dataclass
class Preview:
    point: np.ndarray
    status: str
    message: str
    targets: dict
    path: list
    contact: dict | None = None

    @property
    def valid(self):
        return self.status in ("ok", "near")


def _wrap_near(angle, low, high, reference):
    first = ceil((low - angle - 1e-9) / tau)
    last = floor((high - angle + 1e-9) / tau)
    if first > last:
        return None
    turns = min(last, max(first, round((reference - angle) / tau)))
    return min(high, max(low, angle + turns * tau))


class PlanarArm:
    """大臂、有效小臂的长度和相位都从显示姿态反求，支持反向轴和非零 ref。"""

    def __init__(self, engine, *, constrained=True):
        joints = engine._joints
        chain = [n for n in engine.tip_chain if joints[n].actuator is not None]
        self._geometry(joints, chain, engine.data, engine._tip)
        zone = getattr(engine, "dead_zone", None) if constrained else None
        if zone is not None:
            self.low = np.array(zone.low[:2])
            self.high = np.array(zone.high[:2])

    @classmethod
    def from_frozen(cls, scene):
        """从当前线程的冻结游标恢复两根独立轴的几何，其他关节保持冻结姿态。"""
        names = {scene.joints[n].index: n for n in scene.names}
        if len(names) != 2 or set(scene.tip_joints) != set(names):
            raise ValueError("末端运动链须由所选两个独立转轴描述，工具链含其他联动轴时不能比较")
        chain = [names[j] for j in scene.tip_joints]
        scene.pose(scene.start)
        arm = cls.__new__(cls)
        arm._geometry(scene.joints, chain, scene.data, scene.tip)
        return arm

    def _geometry(self, joints, chain, data, tip):
        if len(chain) < 2 or any(joints[n].kind != "hinge" for n in chain):
            raise ValueError("需要两根平行的主动旋转轴")
        # 同心腕轴只改变工具朝向。保留它的模型限位供死区使用，XY 逆解仍为两轴。
        self.angle_limits = tuple((n, joints[n].minimum, joints[n].maximum) for n in chain[:3])
        self.names = tuple(chain[:2])
        pair = [joints[n] for n in self.names]
        a, b = (j.index for j in pair)
        self.normal = data.xaxis[a].copy()
        dot = self.normal @ data.xaxis[b]
        if abs(dot) < 1 - 1e-8:
            raise ValueError("两根转轴不平行")
        self.sign = 1 if dot > 0 else -1
        self.addr = [j.q for j in pair]
        self.reference = data.qpos[self.addr].copy()
        self.low = np.array([j.minimum for j in pair])
        self.high = np.array([j.maximum for j in pair])
        if not np.isfinite([self.low,self.high]).all() or np.any(self.high<=self.low):
            raise ValueError("关节缺少适用于拖动的有限角度范围")
        end = data.site_xpos[tip]
        for n in chain[2:]:
            j = joints[n].index
            if np.linalg.norm(np.cross(end - data.xanchor[j], data.xaxis[j])) > 1e-7:
                raise ValueError("末端还受其他非同心转轴影响")
        def plane(p):
            return p + self.normal * ((end - p) @ self.normal)
        self.center = plane(data.xanchor[a])
        elbow = plane(data.xanchor[b])
        self.upper = float(np.linalg.norm(elbow - self.center))
        self.fore = float(np.linalg.norm(end - elbow))
        if min(self.upper, self.fore) < 1e-6:
            raise ValueError("末端与转轴重合，无法进行双轴拖动")
        self.x = (elbow - self.center) / self.upper
        self.y = np.cross(self.normal, self.x)
        self.bend = atan2((end - elbow) @ self.y, (end - elbow) @ self.x)

    def point(self, angles):
        q1, q2 = np.asarray(angles) - self.reference
        q12 = q1 + self.bend + self.sign * q2
        return (self.center + (self.upper*cos(q1) + self.fore*cos(q12))*self.x
                + (self.upper*sin(q1) + self.fore*sin(q12))*self.y)

    def intersect(self, frame, u, v):
        ray = frame.ray(u, v)
        if ray is None:
            return None
        denominator = ray @ self.normal
        if abs(denominator) < 1e-5:
            return None
        t = ((self.center - frame.eye) @ self.normal) / denominator
        return frame.eye + ray*t if t > 0 else None

    def inverse_branches(self, point, start):
        """几何逆解的有符号肘角以及一组等效关节角。限位和转数由调用方核对。"""
        displacement = np.asarray(point) - self.center
        if not np.isfinite(displacement).all() or abs(displacement @ self.normal) > 1e-6:
            return [], "目标离开了关节运动平面"
        x, y = displacement @ self.x, displacement @ self.y
        cosine = (x*x + y*y - self.upper**2 - self.fore**2) / (2*self.upper*self.fore)
        if abs(cosine) > 1 + 1e-9:
            return [], "超出两段臂长的可达范围"
        bend = acos(max(-1., min(1., cosine)))
        branches = []
        for turn in (bend, -bend):
            first = atan2(y, x) - atan2(self.fore*sin(turn), self.upper+self.fore*cos(turn))
            if abs(x) + abs(y) < 1e-10:
                first = start[0] - self.reference[0]
            branches.append((turn, self.reference + [first, self.sign*(turn-self.bend)]))
        return branches, ""

    def solutions(self, point, start):
        branches, reason = self.inverse_branches(point, start)
        if not branches:
            return [], reason
        candidates = []
        for _, raw in branches:
            q = [_wrap_near(*args) for args in zip(raw, self.low, self.high, start)]
            if None not in q and not any(np.allclose(q, v, rtol=0, atol=1e-8) for v in candidates):
                candidates.append(np.array(q))
        candidates.sort(key=lambda q: np.linalg.norm(q - start))
        return candidates, "" if candidates else "关节限位内无解"

    def outline(self):
        """关节矩形的四条边和域内伸直、折叠的临界圆弧。"""
        curves = []
        # Multiple revolutions retrace the same arc.
        high = np.minimum(self.high, self.low+tau)
        for i in (0, 1):
            fixed = [self.low[i], high[i]] if self.high[i]-self.low[i] < tau else []
            if i == 1:
                offset = self.reference[1] - self.sign*self.bend
                for k in range(ceil((self.low[1]-offset)/pi), floor((high[1]-offset)/pi)+1):
                    fixed.append(offset+k*pi)
            for value in dict.fromkeys(fixed):
                q = self.reference.copy()
                q[i] = value
                curve = []
                for angle in np.linspace(self.low[1-i], high[1-i], 73):
                    q[1-i] = angle
                    curve.append(self.point(q))
                curves.append(np.asarray(curve))
        return curves


class DragScene:
    """预览只改独立的 MuJoCo 数据。每次提交都从最新现场重新检查。"""

    def __init__(self, session, arm):
        self.arm = arm
        self.scene = FrozenScene(session, arm.names)
        joints = session.joints()
        self.control = np.array([joints[n]["target"] for n in arm.names])

    def preview(self, point, *, known=None):
        arm, scene = self.arm, self.scene
        candidates, reason = arm.solutions(point, scene.start)
        if not candidates:
            if scene.dead_zone and reason == "关节限位内无解":
                reason = "模型限位与自定义死区的有效角度范围内无解"
            return Preview(point, "invalid", reason, {}, [])
        blocked = None
        for q in candidates:
            targets = dict(zip(arm.names, map(float, q)))
            trace = []
            first_hit = None
            # Includes the current servo tracking offset and the interpolated command path.
            for start, end in ((scene.start, self.control), (self.control, q)):
                steps = max(1, ceil(np.max(abs(end-start)) / radians(.75)))
                samples = np.linspace(start,end,steps+1)
                extra = known.fractions(arm.names,start,end) if known else ()
                if len(extra):
                    u = np.union1d(np.linspace(0.,1.,steps+1),extra)
                    samples = start + u[:,None]*(end-start)
                for index, sample in enumerate(samples):
                    trace.append(scene.pose(sample))
                    if first_hit is None:
                        hits = scene.contacts(scene.data)
                        if hits:
                            first_hit = hits[0]
                        elif scene.exceeded_follower():
                            first_hit = dict(pair=(scene.exceeded_follower(), "从动轴限位"), pos=trace[-1])
                        elif scene.dead_zone and index:
                            prev = samples[index-1]
                            t = scene.dead_zone.crossing_fraction(arm, prev, sample, trace[-2], trace[-1])
                            if t is not None:
                                cross = arm.point(prev + t * (sample - prev))
                                first_hit = dict(pair=("末端", "圆形死区"), pos=cross.tolist())
            if np.linalg.norm(np.asarray(trace[-1])-point) > 1e-5:
                continue
            if first_hit:
                if blocked is None:
                    blocked = Preview(point, "blocked", "路径受阻 · " + " / ".join(first_hit["pair"]),
                                      targets, trace, first_hit)
                continue
            margin = np.minimum(q - arm.low, arm.high - q)
            near = margin.min() <= radians(5)
            msg = f"{arm.names[margin.argmin()]} 距限位 {np.rad2deg(margin.min()):.1f}°" if near else "本段采样未见接触"
            if blocked:
                msg = "已改用另一肘形 · "+msg+"（最近肘形受阻 · "+" / ".join(blocked.contact["pair"])+"）"
            return Preview(point, "near" if near else "ok", msg, targets, trace)
        return blocked or Preview(point, "invalid", "模型联动超出双轴解算范围", {}, [])
