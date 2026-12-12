"""从示教的逐步驱动指令提取可编辑路点。全程不写入现场仿真。"""
from dataclasses import dataclass
from functools import cached_property
from hashlib import sha256
from math import isclose, radians
from pathlib import Path

import numpy as np

from .motion_replay import _pack
from .motion_timing import fixed_steps
from .teach import _read_segments, _summary
from .waypoints import MAX_POINTS, Plan, finite


def _check(cancelled):
    if cancelled is not None and cancelled.is_set():
        raise InterruptedError("已取消提取示教路点")


@dataclass(frozen=True)
class TeachingModel:
    model: dict
    digest: str | None
    files: dict

    @classmethod
    def capture(cls, session):
        """在主线程取编译时的模型定义。后台不读取可能正在运动的 MjData。"""
        engine = session.engine
        archive = engine._motion_archive
        return cls(session.waypoint_model(), archive[0] if archive else None,
                   {} if archive else engine._recording_files.copy())


@dataclass
class Recording:
    path: Path
    meta: dict
    sections: list
    stamp: tuple = ()

    @classmethod
    def read(cls, path, cancelled=None):
        path = Path(path)
        before = path.stat()
        meta, sections = _read_segments(path, cancelled)
        after = path.stat()
        stamp = (before.st_mtime_ns, before.st_size)
        if stamp != (after.st_mtime_ns, after.st_size):
            raise ValueError("读取期间示教记录发生变化，请重新选择已结束的记录")
        return cls(path, meta, sections, stamp)

    def summaries(self):
        return [_summary(s) for s in self.sections]

    def take(self, snapshot, segment=0, cancelled=None):
        """只保留真正能驱动的关节。第 i 行是第 i 个物理步实际使用的目标。"""
        if type(segment) is not int or not 0 <= segment < len(self.sections):
            raise ValueError("选择的示教段不存在")
        section = self.sections[segment]
        config, model = section["config"], snapshot.model
        drives, dt = model["drives"], model["timestep"]
        initial = config["initial_targets"]
        if not section["ended"]:
            raise ValueError("此段缺少结束事件，无法确认目标与时长。请选完整的示教记录。")
        if not drives or not isinstance(initial, dict) or initial.keys() != drives.keys():
            raise ValueError("示教缺少初始驱动目标，或驱动关节与模型不匹配")
        if config["dt"] != dt or self.meta["sha256"] != (snapshot.digest or _pack(snapshot.files)[0]):
            raise ValueError("当前模型、场景或物理步长与示教记录不一致，请先切回原工程配置")
        _check(cancelled)
        n = round((section["end"]-section["start"])/dt)
        origin = config["origin_tick"]
        if (type(origin) is not int or n < 0 or abs(section["start"]-origin*dt) > 1e-7
                or abs(section["end"]-(origin+n)*dt) > 1e-7):
            raise ValueError("示教段起止时间与物理步不一致")
        if (n+2)*len(drives) > 4_000_000:
            raise ValueError("此段超过 400 万个“物理步 × 驱动轴”数据点，请分段录制或使用原始复演")

        Plan(model, [(dt, initial)]).validate()
        # 录制在物理步开始时写入，Session.schedule 按该步结束时间求值。
        # 0 行明确给出入场姿态。相同 tick 的同一轴只保留最后一条生效指令。
        raw = np.empty((n+2, len(drives)), dtype=float)
        raw[0] = [initial[name] for name in drives]
        pose = raw[0].copy()
        columns = {name: i for i, name in enumerate(drives)}
        last = 0
        for i, (tick, name, value) in enumerate(section["commands"]):
            if i % 1024 == 0:
                _check(cancelled)
            if not last <= tick <= n or name not in drives:
                raise ValueError("示教驱动名称或指令时序与本段不符")
            _, low, high = drives[name]
            if not low <= value <= high:
                raise ValueError(f"示教目标超出 {name} 限位")
            if tick > last:
                raw[last+1:tick+1] = pose
                last = tick
            pose[columns[name]] = value
        raw[last+1:] = pose
        tail = not np.array_equal(raw[-1], raw[-2])
        if not tail:
            raw = raw[:-1]
        if len(raw) < 2:
            raise ValueError("此段没有经过物理步，也没有新的驱动目标")
        return Take(model, raw, tail, self.path.name, segment)


def _smooth(raw, radius, cancelled):
    if not radius:
        return raw
    # 对等间隔物理步作居中均值，向首尾对称缩窗，首尾与恒值段保持原目标。
    i = np.arange(len(raw))
    reach = np.minimum(np.minimum(i, len(raw)-1-i), radius)
    out = np.empty_like(raw)
    for col, values in enumerate(raw.T):
        _check(cancelled)
        total = np.concatenate(([0.], np.cumsum(values-values[0])))
        average = (total[i+reach+1]-total[i-reach])/(2*reach+1) + values[0]
        out[:, col] = average.clip(values.min(), values.max())
    out[0], out[-1] = raw[0], raw[-1]
    return out


def _fit(values, tolerance, cancelled, anchors):
    """按整段三次插值最大误差分割。所有驱动轴共享一组时刻。"""
    fitted = np.empty_like(values)
    keys = sorted({0, len(values)-1, *anchors})
    if len(keys) > MAX_POINTS:
        raise ValueError(f"保留停顿需要超过 {MAX_POINTS} 个路点，请分段录制或取消保留长停顿")
    pending = list(zip(keys, keys[1:]))
    while pending:
        _check(cancelled)
        a, b = pending.pop()
        u = np.arange(b-a+1, dtype=float)/(b-a)
        w = u*u*(3.-2.*u)
        worst = 1.
        split = None
        for col, tol in enumerate(tolerance):
            v = values[a:b+1, col]
            estimate = v[0]+(v[-1]-v[0])*w
            estimate[-1] = v[-1]
            error = np.abs(estimate-v)
            index = int(error.argmax())
            if error[index] > worst*tol:
                worst = error[index]/tol
                split = a+index
            fitted[a:b+1, col] = estimate
        if split is None:
            continue
        if len(keys) >= MAX_POINTS:
            raise ValueError(f"需要超过 {MAX_POINTS} 个路点，请增大容差、加长平滑窗口或取消保留长停顿")
        keys.append(split)
        pending.extend(((a, split), (split, b)))
    return sorted(keys), fitted


@dataclass
class Take:
    model: dict
    raw: np.ndarray
    tail: bool
    source: str
    segment: int

    def extract(self, *, degrees=.5, millimetres=.25, radius_ms=40., lead_s=.5, preserve_holds=True, cancelled=None):
        """容差约束平滑后曲线，单独报告与原始指令的总误差。"""
        if (not all(finite(x) for x in (degrees, millimetres, radius_ms, lead_s))
                or min(degrees, millimetres, lead_s) <= 0 or radius_ms < 0):
            raise ValueError("容差和入场时间须为正数，平滑半径不能为负数")
        if type(preserve_holds) is not bool:
            raise ValueError("保留各轴长停顿须为布尔值")
        drives, dt = self.model["drives"], self.model["timestep"]
        radius = min((len(self.raw)-1)//2, round(radius_ms/(1000*dt)))
        lead = max(1, round(lead_s/dt))
        tolerance = [radians(degrees) if spec[0] == "hinge" else millimetres/1000 for spec in drives.values()]
        smoothed = _smooth(self.raw, radius, cancelled)
        anchors = []
        if preserve_holds:
            # Protect each axis independently: one may stay put while another moves.
            minimum = fixed_steps(.5, dt)
            for col, values in enumerate(self.raw.T):
                _check(cancelled)
                changes = np.flatnonzero(values[1:] != values[:-1]) + 1
                starts = np.r_[0, changes]
                ends = np.r_[changes-1, len(values)-1]
                held = ends-starts >= minimum
                for a,b in zip(starts[held].tolist(), ends[held].tolist()):
                    anchors.extend((a,b))
                    if radius:
                        smoothed[a:b+1,col] = values[a]
        keys, fitted = _fit(smoothed, tolerance, cancelled, anchors)
        rows = [((lead+k)*dt, dict(zip(drives, smoothed[k].tolist()))) for k in keys]
        origin = (f"{self.source} 第 {self.segment+1} 段，平滑半径 {radius*dt*1000:g} ms，"
                  f"提取容差 {degrees:g}° / {millimetres:g} mm")
        if anchors:
            origin += f"，各轴共保留 {len(anchors)//2} 段至少 0.5 s 的恒定目标"
        plan = Plan(self.model, rows, origin=origin).validate()
        stats = self.compare(fitted, smoothed, cancelled)
        return Preview(self, plan, keys, fitted, stats, radius*dt*1000, smoothed)

    def compare(self, fitted, smoothed, cancelled=None):
        drives, dt = self.model["drives"], self.model["timestep"]
        stats = {}
        for i, (name, spec) in enumerate(drives.items()):
            _check(cancelled)
            hinge = spec[0] == "hinge"
            scale = 180/np.pi if hinge else 1000.
            delta = (fitted[1:, i]-self.raw[1:, i])*scale
            peak = int(np.argmax(np.abs(delta)))
            stats[name] = dict(unit="°" if hinge else "mm", peak=float(abs(delta[peak])),
                               rms=float(np.sqrt(np.mean(delta**2))), peak_s=(peak+1)*dt,
                               fit_peak=float(np.abs(fitted[:, i]-smoothed[:, i]).max()*scale))
        return stats


@dataclass
class Preview:
    take: Take
    plan: Plan
    keys: list
    fitted: np.ndarray
    stats: dict
    radius_ms: float
    smoothed: np.ndarray

    @cached_property
    def signature(self):
        """绑定提取的时刻与整帧姿态，防止算法或文件改变后把微调套在另一帧。"""
        digest = sha256(np.asarray(self.keys, dtype="<i8").tobytes())
        drives = self.plan.model["drives"]
        rows = [[t, *(pose[name] for name in drives)] for t, pose in self.plan.points]
        digest.update(np.asarray(rows, dtype="<f8").tobytes())
        return digest.hexdigest()

    def revise(self, changes, cancelled=None):
        """用指定的相对物理步与 SI 目标重算预览；修改副本，首末时刻固定。"""
        if not changes:
            return self
        _check(cancelled)
        keys = self.keys.copy()
        lead = self.plan.points[0][0]
        dt = self.take.model["timestep"]
        rows = self.plan.points.copy()
        for index, (tick, targets) in changes.items():
            if type(index) is not int or not 0 <= index < len(keys) or type(tick) is not int:
                raise ValueError("关键帧编号或物理步无效")
            keys[index] = tick
            rows[index] = ((round(lead/dt)+tick)*dt, targets.copy())
        if keys[0] != 0 or keys[-1] != len(self.take.raw)-1 or any(a >= b for a, b in zip(keys, keys[1:])):
            raise ValueError("首末时刻固定，中间关键帧须按物理步严格递增")
        plan = Plan(self.plan.model, rows, origin=self.plan.origin + "，已手动微调").validate()
        drives = self.take.model["drives"]
        poses = np.asarray([[pose[name] for name in drives] for _, pose in rows])
        fitted = np.empty_like(self.fitted)
        for i, (a, b) in enumerate(zip(keys, keys[1:])):
            _check(cancelled)
            u = np.arange(b-a+1, dtype=float)/(b-a)
            w = (u*u*(3.-2.*u))[:, None]
            fitted[a:b+1] = poses[i] + (poses[i+1]-poses[i])*w
            fitted[b] = poses[i+1]
        stats = self.take.compare(fitted, self.smoothed, cancelled)
        return Preview(self.take, plan, keys, fitted, stats, self.radius_ms, self.smoothed)

    def edit_row(self, index, seconds, joint, displayed, *, keep_target=False):
        """解析一行输入，时间以入场完成为零。返回经过验证的物理步和整帧 SI 目标。"""
        if type(index) is not int or not 0 <= index < len(self.keys):
            raise ValueError("请选择有效的关键帧")
        if not finite(seconds) or not finite(displayed):
            raise ValueError("时间和目标必须是有限数值")
        drives, dt = self.take.model["drives"], self.take.model["timestep"]
        if not 0 <= seconds <= (len(self.take.raw)-1)*dt + 1e-10:
            raise ValueError("时刻超出本段录制范围")
        tick = round(seconds/dt)
        if index in (0, len(self.keys)-1):
            if tick != self.keys[index]:
                raise ValueError("动作首末时刻固定，可修改这两帧的姿态")
        elif not self.keys[index-1] < tick < self.keys[index+1]:
            raise ValueError("时刻对齐物理步后，必须严格位于相邻两帧之间")
        if joint not in drives:
            raise ValueError("请选择主动关节")
        pose = self.plan.points[index][1].copy()
        if keep_target:
            return tick, pose
        kind, low, high = drives[joint]
        scale = 180/np.pi if kind == "hinge" else 1000.
        si = displayed / scale
        if not low <= si <= high:
            edge = min(high, max(low, si))
            if not isclose(si, edge, rel_tol=1e-14, abs_tol=1e-12):
                unit = "°" if kind == "hinge" else "mm"
                raise ValueError(f"{joint} 的目标须在 [{low*scale:g}, {high*scale:g}] {unit} 内")
            si = edge
        pose[joint] = si
        return tick, pose
