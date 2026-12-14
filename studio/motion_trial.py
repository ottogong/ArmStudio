"""在调用方准备的独立 Session.fork() 上试走。时间相对试走起点，长度、角度采用 SI。"""
from dataclasses import dataclass, field
from math import dist, isfinite, sqrt
from time import monotonic

import mujoco as mj
import numpy as np

from .collision_planning import FrozenScene
from .motion_timing import fixed_steps


@dataclass(slots=True)
class Sample:
    step: int
    time: float
    target_tip: list
    tip: list
    targets: dict
    feedback: dict
    velocity: dict
    qpos: list
    tip_error: float
    speed: float


@dataclass
class Trial:
    code: str = "error"
    message: str = ""
    steps: int = 0
    duration: float = 0.
    elapsed: float = 0.
    first_hit: dict | None = None
    first_limit: dict | None = None
    peak_tip_error: float = 0.
    peak_speed: float = 0.
    peak_joint_error: dict = field(default_factory=dict)
    peak_joint_speed: dict = field(default_factory=dict)
    peak_excess: dict = field(default_factory=dict)
    command_end_error: float | None = None
    end_error: float | None = None
    lag_s: float | None = None
    samples: list = field(default_factory=list)

    @property
    def complete(self):
        return self.code in ("complete", "collision", "limit")

    @property
    def ok(self):
        return self.code == "complete"


class _Halfway:
    """First TCP leg, projected onto its chord. Interpolate crossings between steps."""
    def __init__(self, scene, times, poses):
        self.project = None
        self.when = [None, None]
        self.previous = [None, None]
        self.last = 0.
        start = np.array(scene.pose([poses[0][n] for n in scene.names]))
        for i, pose in enumerate(poses[1:], 1):
            if pose == poses[0]:
                continue
            direction = np.subtract(scene.pose([pose[n] for n in scene.names]), start)
            square = direction @ direction
            if square > 1e-12:
                self.start = start
                self.project = direction / square
                # A later waypoint can trigger an unrelated crossing.
                self.until = times[i] if i+1 < len(times) else float("inf")
                break

    def update(self, t, goal, tip):
        if self.project is None or t > self.until + 1e-10:
            return None
        for i, point in enumerate((goal, tip)):
            pos = float((point - self.start) @ self.project)
            old = self.previous[i]
            if old is None and pos >= .5:
                self.project = None
                return None
            if self.when[i] is None and old is not None and old < .5 <= pos:
                self.when[i] = self.last + (.5 - old) * (t - self.last) / (pos - old)
            self.previous[i] = pos
        self.last = t
        if None not in self.when:
            self.project = None
            return self.when[1] - self.when[0]
        return None


def trial(shadow, points, *, limits=None, cancelled=lambda: False, settle_s=.35,
          max_steps=30000, timeout=12., max_samples=600, on_sample=None):
    """Consume an independent, unrecorded shadow. Caller owns it and closes it in finally.

    Step budgets are software preview limits. Detection uses every post-step state,
    including the starting state and the optional period after the final command.
    Sampling thins only the display. on_sample sees every original sample synchronously.
    None for max_steps or timeout removes that preview budget for an offline run.
    """
    out = Trial()
    last = peak = None

    def finish(code, message):
        out.code, out.message = code, message
        if last is not None and (not out.samples or last.step != out.samples[-1].step):
            out.samples.append(last)
        if peak is not None and all(s.step != peak.step for s in out.samples):
            out.samples.append(peak)
            out.samples.sort(key=lambda s: s.step)
        return out

    try:
        if type(max_samples) is not int or not 6 <= max_samples <= 10000:
            raise ValueError("预演显示采样数须在 6 至 10000 之间")
        if ((max_steps is not None and (type(max_steps) is not int or max_steps < 1))
                or (timeout is not None and (not isfinite(timeout) or timeout <= 0))
                or not isfinite(settle_s) or settle_s < 0):
            raise ValueError("预演步数和软件时限须为正，收尾时长须为非负有限数")
        if shadow.teach.active or shadow.recording_reference() or shadow.image_sink is not None:
            raise ValueError("请在独立的仿真副本上试走，不能使用当前工作台或录像会话")
        deadline = monotonic() + timeout if timeout is not None else None
        if cancelled():
            return finish("cancelled", "已取消预演")
        scene = FrozenScene(shadow)
        shadow.schedule(points, limits=limits)
        _, times, poses, _ = shadow._motion
        dt = shadow.dt
        out.duration = times[-1]
        max_motion = fixed_steps(out.duration, dt)
        tail = fixed_steps(settle_s, dt)
        if max_steps is None:
            max_steps=max_motion+tail
        # Keep the start, both possible events, the peak error, command end and
        # final observed state, even if they fall between ordinary samples.
        stride = min(max_motion + tail, max_steps) // (max_samples - 5) + 1
        halfway = _Halfway(scene, times, poses)
        e = shadow.engine
        m, d = e.model, e.data
        axes = [(name, j, int(m.jnt_dofadr[j.index])) for name, j in e._joints.items()]
        profiles = {n: p.memory for n, p in e._profiles.items()}
        out.peak_joint_error = dict.fromkeys(scene.names, 0.)
        out.peak_joint_speed = dict.fromkeys(e._joints, 0.)
        out.peak_excess = dict.fromkeys(e._joints, 0.)
        vel = np.empty(6)
        shadow.start()
        while True:
            if cancelled():
                return finish("cancelled", "已取消预演")
            if deadline is not None and monotonic() >= deadline:
                return finish("budget", "软件预演已达用时预算，剩余轨迹未检查")
            if last is not None:
                if out.steps >= max_steps:
                    return finish("budget", "软件预演已达步数预算，剩余轨迹未检查")
                if not shadow.trajectory_active:
                    tail -= 1
                previous = d.time
                shadow.step()
                if abs(d.time - previous - dt) > dt * 1e-6 or not isfinite(d.time):
                    return finish("error", "仿真时间没有按固定步长推进，试走未完成")
                out.steps += 1
                out.elapsed = out.steps * dt
            t = out.elapsed
            tip = d.site_xpos[e._tip].tolist()
            targets, feedback, velocity = {}, {}, {}
            keep = out.steps % stride == 0
            for name, joint, dof in axes:
                actual = feedback[name] = float(d.qpos[joint.q])
                v = velocity[name] = float(d.qvel[dof])
                out.peak_joint_speed[name] = max(out.peak_joint_speed[name], abs(v))
                if joint.actuator is not None:
                    raw = profiles[name][0] if name in profiles else d.ctrl[joint.actuator]
                    target = targets[name] = float(raw)
                    out.peak_joint_error[name] = max(out.peak_joint_error[name], abs(target - actual))
                lo, hi = m.jnt_range[joint.index]
                excess = actual - min(float(hi), max(float(lo), actual))
                out.peak_excess[name] = max(out.peak_excess[name], abs(excess))
                if out.first_limit is None and abs(excess) > 1e-8:
                    out.first_limit = dict(step=out.steps, time=t, joint=name, excess=excess, tip=tip)
                    keep = True
            if out.first_hit is None and (d.ncon or scene.dead_zone is not None):
                contacts = scene.contacts(d)
                if contacts:
                    out.first_hit = dict(min(contacts, key=lambda c: c["distance"]),
                                         step=out.steps, time=t, tip=tip)
                    keep = True
            target_tip = scene.pose([targets[name] for name in scene.names])
            error = dist(tip, target_tip)
            mj.mj_objectVelocity(m, d, mj.mjtObj.mjOBJ_SITE, e._tip, vel, 0)
            speed = sqrt(float(vel[3:] @ vel[3:]))
            if not (isfinite(error) and isfinite(speed) and np.isfinite(d.qpos).all()
                    and np.isfinite(d.qvel).all() and np.isfinite(d.ctrl).all()):
                raise ValueError("物理反馈出现非有限数值，试走未完成")
            out.peak_tip_error = max(out.peak_tip_error, error)
            out.peak_speed = max(out.peak_speed, speed)
            if out.lag_s is None:
                out.lag_s = halfway.update(t, target_tip, tip)
            if not shadow.trajectory_active and out.steps == max_motion:
                out.command_end_error = error
                keep = True
            last = Sample(out.steps, t, target_tip, tip, targets, feedback, velocity,
                          d.qpos.tolist(), error, speed)
            if on_sample is not None:
                on_sample(last)
            if peak is None or last.tip_error > peak.tip_error:
                peak = last
            if keep:
                out.samples.append(last)
            if not shadow.trajectory_active and out.steps < max_motion:
                return finish("error", f"预演命令在第 {out.steps}/{max_motion} 步提前结束，剩余轨迹未检查")
            if not shadow.trajectory_active and tail == 0:
                out.end_error = error
                if out.first_hit:
                    return finish("collision", "试走发生接触 · " + " / ".join(out.first_hit["pair"]))
                if out.first_limit:
                    return finish("limit", "试走反馈超出关节限位 · " + out.first_limit["joint"])
                return finish("complete", "试走完成，未检测到机械臂接触或关节越程")
            if shadow.trajectory_active and out.steps >= max_motion:
                return finish("error", "预演步数与命令时钟不一致，轨迹未完成")
    except (ArithmeticError, AttributeError, KeyError, TypeError, ValueError, RuntimeError) as exc:
        return finish("error", f"未完成试走 · {exc}")
