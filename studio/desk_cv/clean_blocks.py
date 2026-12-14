"""按 CV 帧的单调采集时间，独立维护每块方块的五秒实测窗口。单位 mm、度。"""
from collections import deque
from dataclasses import dataclass, field
from math import atan2, cos, degrees, hypot, isfinite, radians, sin
from statistics import median


WINDOW_S = 5.
MATCH_MM = 25.  # 半个方块边长，换号时按同色近邻找回。
MOVE_MM = 4.
TURN_DEG = 5.
CONFIRM = 3


def _distance(a, b):
    return hypot(a[0] - b[0], a[1] - b[1])


def _consistent(a, b):
    return _distance(a, b) <= MOVE_MM and abs((a[2] - b[2] + 45) % 90 - 45) <= TURN_DEG


def _estimate(history):
    poses = [s.pose for s in history]
    center = median(p[0] for p in poses), median(p[1] for p in poses)
    count = (len(poses) + 1) // 2
    keep = sorted(poses, key=lambda p: _distance(p, center))[:count]
    # 正方形旋转 90° 后重合，先乘四取圆均值，避免 89° 和 1° 平均成 45°。
    angles = [radians(4 * p[2]) for p in keep]
    theta = degrees(atan2(sum(map(sin, angles)), sum(map(cos, angles)))) / 4 % 90
    return (sum(p[0] for p in keep) / count, sum(p[1] for p in keep) / count,
            0. if theta >= 90 else theta)


@dataclass(frozen=True)
class _Sample:
    stamp: float
    source: int
    color: str
    pose: tuple


def _sample(row, stamp):
    if not row.get("fresh") or row.get("schedule") == "WAIT" or row.get("measured_at_s", stamp) != stamp:
        return None
    try:
        raw = row.get("raw_xytheta")
        if raw is None:
            raw = row["x_mm"], row["y_mm"], row["theta_deg"]
        x, y, angle = map(float, raw)
        if row["color"] in ("R", "G", "B") and all(map(isfinite, (x, y, angle))):
            return _Sample(stamp, int(row["id"]), row["color"], (x, y, angle % 90))
    except (KeyError, TypeError, ValueError, OverflowError):
        pass
    return None


@dataclass
class _Block:
    key: int
    color: str
    history: deque = field(default_factory=deque)
    pending: deque = field(default_factory=deque)
    confirmed: bool = False
    pose: tuple | None = None

    def expire(self, stamp):
        n = len(self.history)
        for queue in (self.history, self.pending):
            while queue and stamp - queue[0].stamp >= WINDOW_S:
                queue.popleft()
        if not self.history:
            # 旧位置超时，尚未确认的新位置仍须凑足三次。
            self.history, self.pending = self.pending, deque()
            self.confirmed = False
        if self.history and (not self.confirmed or len(self.history) != n):
            self.pose = _estimate(self.history)

    def add(self, sample):
        agrees = (_consistent(self.pose, sample.pose) if self.confirmed else
                  all(_consistent(s.pose, sample.pose) for s in self.history))
        if not agrees:
            # 暂存跳点。只有一组相互一致的新实测才能覆盖已确认的位置。
            if any(not _consistent(s.pose, sample.pose) for s in self.pending):
                self.pending.clear()
            self.pending.append(sample)
            if len(self.pending) < CONFIRM:
                return
            self.history, self.pending = self.pending, deque()
        else:
            self.pending.clear()
            self.history.append(sample)
        self.confirmed |= len(self.history) >= CONFIRM
        self.pose = _estimate(self.history)

    def row(self, stamp, schedules):
        latest = self.history[-1]
        source = self.pending[-1].source if self.pending else latest.source
        return dict(id=self.key, color=self.color, source_id=source, x_mm=self.pose[0],
                    y_mm=self.pose[1], theta_deg=self.pose[2], samples=len(self.history),
                    used=(len(self.history)+1)//2, measured_at_s=latest.stamp,
                    age_s=stamp-latest.stamp, fresh=latest.stamp == stamp, stable=not self.pending,
                    schedule=schedules.get(source, "MISSING"))


class BlockCleaner:
    def __init__(self):
        self.reset()

    def reset(self):
        self._blocks = {}
        self._next_id = 1
        self._last = None
        self.tcp_history = deque()

    def _distinct(self, samples):
        # 两个 50 mm 方块的中心不可能相距不足 25 mm。重复候选保留最贴近原位的一项。
        def proximity(s):
            return min((_distance(s.pose, b.pose) for b in self._blocks.values() if s.color == b.color),
                       default=float("inf"))

        result = []
        for sample in sorted(samples, key=proximity):
            if not any(s.color == sample.color and _distance(s.pose, sample.pose) < MATCH_MM for s in result):
                result.append(sample)
        return result

    def _match(self, observations, schedules):
        # 先按同色实测位置一对一匹配，避免漏检后跟踪器换号或邻块交换编号。
        pairs = []
        for s in observations:
            for b in self._blocks.values():
                if b.color != s.color:
                    continue
                distance = _distance(s.pose, b.pose)
                pending = _distance(s.pose, b.pending[-1].pose) if b.pending else float("inf")
                same = s.source == b.history[-1].source
                # 一次跳点不能把另一个已确认邻块的观测抢走。
                if distance < MATCH_MM:
                    pairs.append((0, distance, not same, b.key, s.source))
                elif pending < MATCH_MM:
                    pairs.append((1, pending, not same, b.key, s.source))
                elif same:
                    pairs.append((2, distance, False, b.key, s.source))
        matched, taken = {}, set()
        for _, _, _, key, source in sorted(pairs):
            if key not in taken and source not in matched:
                matched[source] = key
                taken.add(key)

        # 大幅挪动可能同时换号。只有一块同色目标消失、一块新出现才尝试接续，
        # 仍走三次复核。轮候中的原编号属于可见目标，不分给新出现的方块。
        for color in ("R", "G", "B"):
            missing = [b for b in self._blocks.values() if b.color == color and b.key not in taken
                       and b.confirmed and b.history[-1].source not in schedules]
            new = [s for s in observations if s.color == color and s.source not in matched]
            if len(missing) == len(new) == 1:
                matched[new[0].source] = missing[0].key
        return matched

    def update(self, rows, stamp, tcp=None):
        """每个新逻辑帧调用一次，包括无候选的空帧。断流、换标定或移机时 reset。"""
        stamp = float(stamp)
        if not isfinite(stamp):
            raise ValueError("采集时刻必须是有限数值")
        if self._last is not None and stamp <= self._last:
            return [dict(b.row(self._last, {}), fresh=False) for b in self._blocks.values() if b.confirmed]
        self._last = stamp
        point = None if tcp is None else tuple(map(float, tcp))
        self.tcp_history.append((stamp, point))
        while stamp - self.tcp_history[0][0] >= WINDOW_S:
            self.tcp_history.popleft()
        for key, block in list(self._blocks.items()):
            block.expire(stamp)
            if not block.history:
                del self._blocks[key]

        schedules, samples = {}, {}
        for row in rows:
            schedules[row.get("id")] = row.get("schedule", "ALL")
            sample = _sample(row, stamp)
            if sample is not None:
                samples.setdefault(sample.source, sample)
        observations = self._distinct(samples.values())
        matched = self._match(observations, schedules)
        for sample in observations:
            key = matched.get(sample.source)
            if key is None:
                key = sample.source if sample.source not in self._blocks else self._next_id
                self._next_id = max(key + 1, self._next_id)
                self._blocks[key] = _Block(key, sample.color)
            self._blocks[key].add(sample)
        return [b.row(stamp, schedules) for b in self._blocks.values() if b.confirmed]
