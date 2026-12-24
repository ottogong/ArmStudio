"""单轴传动台。独立 MuJoCo 现场，电机量折算到负载侧，所有内部量用 SI。"""
from collections import deque
from math import ceil, copysign, floor, isfinite
from random import Random

import mujoco as mj
import numpy as np


_MODES = ("kinematic", "dynamic", "nonideal")
_BAD = tuple(int(w) for w in (mj.mjtWarning.mjWARN_BADQPOS, mj.mjtWarning.mjWARN_BADQVEL,
                               mj.mjtWarning.mjWARN_BADQACC, mj.mjtWarning.mjWARN_BADCTRL))


def _clip(value, low, high):
    return max(low, min(high, value))


def _ticks(seconds, dt):
    return max(0, ceil(seconds / dt - 1e-12))


def _limits(model, joint, limit):
    low, high = -limit, limit
    a, i = joint.actuator, joint.index
    for enabled, bounds in ((model.actuator_forcelimited[a], model.actuator_forcerange[a]),
                            (model.jnt_actfrclimited[i], model.jnt_actfrcrange[i])):
        if enabled:
            low, high = max(low, float(bounds[0])), min(high, float(bounds[1]))
    if not low <= 0 <= high or low >= high:
        raise ValueError("所选轴力限幅必须包含零，且有非空范围")
    return low, high


class _Controller:
    """位置 PID。微分取测量值，积分只保留朝未饱和区间的增量。"""
    def __init__(self, cfg, dt, limits, delay, initial):
        self.cfg, self.dt = cfg, dt
        self.lower, self.upper = limits
        self.queue = deque()
        self.delay = delay
        self.previous = initial
        self.rate = self.integral = 0.

    def advance(self, target, measured, velocity, acceleration):
        p = self.cfg
        error = target - measured
        # First-order filtered finite difference, time constant one sample.
        self.rate += .5 * ((measured - self.previous) / self.dt - self.rate)
        self.previous = measured
        base = (p["kp"] * error - p["kd"] * self.rate + self.integral
                + p["ff_velocity"] * velocity + p["ff_acceleration"] * acceleration)
        delta = p["ki"] * self.dt * error
        if not isfinite(base) or not isfinite(delta):
            raise ValueError("控制量无效，请减小增益或输入幅度")
        allowed = _clip(delta, min(0., self.lower - base), max(0., self.upper - base))
        self.integral += allowed
        command = _clip(base + allowed, self.lower, self.upper)
        self.queue.append((command, command != base + delta))
        return self.queue.popleft() if len(self.queue) > self.delay else (0., False)


class _Transmission:
    """隐式耦合的附加转子和 MuJoCo 负载。弹性只在接触的齿面上传力。"""
    def __init__(self, cfg, dt, model, dof, position, velocity):
        self.q, self.v = position, velocity
        self.dt, self.dof = dt, dof
        self.inverse = np.empty((1, model.nv))
        self.unit = np.zeros_like(self.inverse)
        self.unit[0, dof] = 1.
        self.motor_response = dt / cfg["inertia"]
        self.k = cfg["stiffness"]
        self.slope = self.k * dt + cfg["damping"]
        self.half_gap = .5 * (cfg["backlash"] + cfg["play"])
        self.static, self.kinetic = cfg["static_friction"], cfg["kinetic_friction"]

    def _link(self, separation, relative_free, response):
        # Solve F = k (e + h v - flank) + b v, v = v_free - response * F.
        # With a gap, a tooth can push, never pull on the receding flank.
        denom = 1. + self.slope * response
        if not self.half_gap:
            return (self.k * separation + self.slope * relative_free) / denom
        predicted = separation + self.dt * relative_free
        if abs(predicted) <= self.half_gap:
            return 0.
        sign = copysign(1., predicted)
        force = (self.k * (separation - sign * self.half_gap) + self.slope * relative_free) / denom
        # At a newly engaged tooth the damper cannot act during free travel.
        # Bound its impulse so it cannot put the predicted endpoint back in
        # the gap while simultaneously exerting a contact force.
        maximum = (abs(predicted) - self.half_gap) / (self.dt * response)
        return sign * _clip(sign * force, 0., maximum)

    def advance(self, model, data, q, effort):
        # Local response to one generalized force. Include implicit damping on
        # this DOF. Contacts, constraints and all DOFs are stepped by MuJoCo.
        mj.mj_solveM(model, data, self.inverse, self.unit)
        inv = float(self.inverse[0, self.dof])
        if not isfinite(inv) or inv <= 0:
            raise ValueError("关节等效质量无效")
        h = self.dt
        damp = float(model.dof_damping[self.dof])
        gain = h / (1. + h * inv * damp)
        velocity = float(data.qvel[self.dof])
        load_free = velocity + gain * float(data.qacc[self.dof])
        a, b = self.motor_response, gain * inv
        motor_free = self.v + a * effort
        separation = self.q - q
        # Find the friction force that would bring the load to rest. While
        # sliding, never let friction alone reverse the direction in one tick.
        hold = -load_free / b - self._link(separation, motor_free, a)
        if abs(velocity) <= 1e-8 and abs(hold) <= self.static:
            friction = hold
        else:
            friction = _clip(hold, -self.kinetic, self.kinetic)
        force = self._link(separation, motor_free - load_free - b * friction, a + b)
        self.v = motor_free - a * force
        self.q += h * self.v
        return force, friction


def _validate(session, cfg, ref, mode):
    if mode not in _MODES:
        raise ValueError("需要 kinematic、dynamic 或 nonideal")
    axis = cfg["axis"]
    j = session.engine._joints.get(axis)
    if (j is None or j.actuator is None or j.kind not in ("hinge", "slide")
            or j.kind != cfg["kind"] or axis in session.engine._coupling):
        raise ValueError("需要与配置同类型的独立主动转轴或直线轴")
    dt, n = session.dt, len(ref["t"])
    if n < 2 or any(len(ref[k]) != n for k in ("target", "velocity", "acceleration")):
        raise ValueError("参考轨迹必须有初态和至少一步，各列等长")
    for i, (t, target, velocity, acceleration) in enumerate(zip(
            ref["t"], ref["target"], ref["velocity"], ref["acceleration"])):
        if (not all(map(isfinite, (t, target, velocity, acceleration))) or abs(t - dt*i) > 1e-8
                or not j.minimum-1e-10 <= target <= j.maximum+1e-10):
            raise ValueError(f"参考轨迹第 {i} 点时间步、限位或数值无效")
    if abs(ref["target"][0] - session.engine.data.qpos[j.q]) > 1e-8:
        raise ValueError("参考起点与仿真初态不符")
    if mode == "nonideal" and (cfg["inertia"] <= 0 or cfg["stiffness"] <= 0):
        raise ValueError("附加惯量与传动刚度必须为正")
    return j


def simulate(session, cfg, ref, mode, *, cancel=None):
    """在调用者的私有副本运行单次对照，返回与参考时刻严格对齐的普通列表。"""
    if cancel and cancel():
        raise InterruptedError("实验已取消")
    joint = _validate(session, cfg, ref, mode)
    with session.fork() as isolated:
        engine = isolated.engine
        model, data = engine.model, engine.data
        # Replace only this position servo. Other axes retain their own
        # controller targets and any original rate/backlash profiles.
        model.actuator_gainprm[joint.actuator, :] = 0.
        model.actuator_biasprm[joint.actuator, :] = 0.
        engine._profiles.pop(cfg["axis"], None)
        return _simulate(engine, joint, cfg, ref, mode, cancel)


def _simulate(engine, joint, cfg, ref, mode, cancel):
    m, d = engine.model, engine.data
    dt = float(m.opt.timestep)
    q, dof = joint.q, int(m.jnt_dofadr[joint.index])
    initial, initial_v = float(d.qpos[q]), float(d.qvel[dof])
    external = float(d.qfrc_applied[dof])
    nonlinear = mode == "nonideal"
    rotor = _Transmission(cfg, dt, m, dof, initial, initial_v) if nonlinear else None
    step = cfg["quantum"] if nonlinear else 0.
    noise = cfg["noise"] if nonlinear else 0.
    bias = cfg["zero"] if nonlinear else 0.
    lag = _ticks(cfg["sensor_delay"], dt) if nonlinear else 0
    rng = Random(cfg["seed"])

    def sense(value):
        return value + bias + (rng.gauss(0., noise) if noise else 0.)

    first = sense(initial)
    readings = deque([first], maxlen=lag + 1)
    limits = _limits(m, joint, cfg["effort_limit"] if nonlinear else float("inf"))
    delay = _ticks(cfg["control_delay"], dt) if nonlinear else 0
    controller = _Controller(cfg, dt, limits, delay, first)
    history = dict(position=[initial], velocity=[initial_v], motor=[initial],
                   measured=[first], command=[initial], effort=[0.], transmitted=[0.],
                   friction=[0.], saturation=[False], integral=[0.])
    span = joint.maximum - joint.minimum
    for i in range(1, len(ref["t"])):
        if cancel and cancel():
            raise InterruptedError("实验已取消")
        command = float(ref["target"][i])
        if step:
            delta = command - initial
            pulses = copysign(floor(abs(delta)/step + .5), delta)
            pulses = _clip(pulses, ceil((joint.minimum-initial)/step), floor((joint.maximum-initial)/step))
            command = initial + pulses * step
        for profile in engine._profiles.values():
            profile.advance()
        friction = 0.
        if mode == "kinematic":
            effort = transmitted = 0.
            saturated = False
        else:
            effort, saturated = controller.advance(command, readings[0], ref["velocity"][i], ref["acceleration"][i])
            if rotor:
                # Baseline acceleration at t[i-1], after advancing the other
                # drive profiles but before applying the new transmission force.
                mj.mj_forward(m, d)
                transmitted, friction = rotor.advance(m, d, float(d.qpos[q]), effort)
            else:
                transmitted = effort
            if not isfinite(transmitted + friction) or abs(transmitted + friction) > 1e12:
                raise ValueError("关节驱动力已发散，请检查参数和仿真时间步")
        d.qfrc_applied[dof] = external + transmitted + friction
        mj.mj_step(m, d)
        d.qfrc_applied[dof] = external
        if mode == "kinematic":
            d.qpos[q], d.qvel[dof] = command, ref["velocity"][i]
        position, velocity = float(d.qpos[q]), float(d.qvel[dof])
        motor = rotor.q if rotor else position
        if (not all(map(isfinite, (motor, position, velocity))) or abs(motor-initial) > 100*span
                or abs(position-initial) > 10*span or any(d.warning.number[k] for k in _BAD)):
            raise ValueError(f"第 {i} 步响应发散，请降低控制增益、减小延迟或检查惯量")
        readings.append(sense(motor))
        history["position"].append(position)
        history["velocity"].append(velocity)
        history["motor"].append(float(motor))
        history["measured"].append(float(readings[0]))
        history["command"].append(command)
        history["effort"].append(float(effort))
        history["transmitted"].append(float(transmitted))
        history["friction"].append(float(friction))
        history["saturation"].append(bool(saturated))
        history["integral"].append(float(controller.integral))
    return history
