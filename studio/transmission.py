"""V2 裸臂的输出轴控制、载荷和 56/16 齿轮外观。"""
from copy import deepcopy
from math import ceil, copysign, cos, isfinite, radians, sin, sqrt
import xml.etree.ElementTree as ET

import mujoco as mj
import numpy as np


AXES = ("J1", "J2")
RATIO = 56 / 16
LIMITS_DEG = {"J1": (-52, 118), "J2": (19, 160)}
# The two flanks are thinned by a combined 0.15 mm at the 35 mm pitch radius.
NOMINAL = dict(backlash_rad=.15 / 35, speed_rad_s=radians(80),
               acceleration_rad_s2=radians(240), torque_nm=1.1)
DEFAULTS = dict(enabled=False, payload_kg=0., J1=NOMINAL.copy(), J2=NOMINAL.copy())
RANGES = dict(backlash_rad=(0., radians(10)), speed_rad_s=(radians(.01), radians(3600)),
              acceleration_rad_s2=(radians(.01), radians(36000)), torque_nm=(.001, 4.))


def canonical_target(engine, axis, value):
    """仅将已知模型的精确标称端点映射到 XML 舍入值，不放宽一般限位。"""
    if axis == "J2" and abs(value) == radians(135) and engine.model.names.startswith(b"V1 B125"):
        joint = engine._joints[axis]
        if (joint.minimum, joint.maximum) == (-2.35619449, 2.35619449):
            return copysign(joint.maximum, value)
    if axis in getattr(engine, "_pinions", ()):
        joint = engine._joints[axis]
        if value < joint.minimum or value > joint.maximum:
            low, high = map(radians, LIMITS_DEG[axis])
            if value == low and 0 < joint.minimum - low <= 5e-12:
                return joint.minimum
            if value == high and 0 < high - joint.maximum <= 5e-12:
                return joint.maximum
    return value


def settings(overrides, initial=None):
    """Merge a partial update without sharing mutable configuration with a caller."""
    result = deepcopy(DEFAULTS if initial is None else initial)
    if type(overrides) is not dict or overrides.keys() - DEFAULTS.keys():
        raise ValueError("传动设置只接受 enabled、payload_kg、J1 和 J2")
    for key, value in overrides.items():
        if key in AXES:
            if type(value) is not dict or value.keys() - NOMINAL.keys():
                raise ValueError(f"{key} 传动参数须为 {', '.join(NOMINAL)} 中的字段")
            result[key].update(value)
        else:
            result[key] = value
    if type(result["enabled"]) is not bool:
        raise ValueError("enabled 必须为 True 或 False")

    def number(v):
        return type(v) is int or (type(v) is float and isfinite(v))

    kg = result["payload_kg"]
    if not number(kg) or not 0 <= kg <= 5:
        raise ValueError("裸臂端点附加质量须在 0 到 5 kg 之间")
    for name in AXES:
        for key, value in result[name].items():
            lo, hi = RANGES[key]
            if key == "torque_nm" and name == "J2":
                hi = 3.
            if not number(value) or not lo <= value <= hi:
                raise ValueError(f"{name} 的 {key} 须在 [{lo:g}, {hi:g}] 范围内")
    return result


def prepare(root, project):
    """Apply limits and mass to the compiled scene only. Leave source XML intact."""
    if root.get("model") != "V2_J1_J2" or "transmission" not in project.data:
        return None
    config = settings(project.data["transmission"])
    if not config["enabled"]:
        return config
    # These six scalars travel with mjSTATE_INTEGRATION in forks and checkpoints.
    ET.SubElement(root, "size", nuserdata="6")
    for name in AXES:
        actuator = root.find(f"./actuator/position[@joint='{name}']")
        if actuator is None:
            raise ValueError(f"传动试验要求 V2 的 {name} 直接位置执行器")
        limit = config[name]["torque_nm"]
        if actuator.get("forcerange") and actuator.get("forcelimited") != "false":
            lo, hi = map(float, actuator.get("forcerange").split())
            if limit > min(-lo, hi) + 1e-12:
                raise ValueError(f"{name} 力矩上限不可超过模型允许的 ±{min(-lo, hi):g} N·m")
        actuator.set("forcelimited", "true")
        actuator.set("forcerange", f"{-limit} {limit}")
    mass = config["payload_kg"]
    if mass:
        forearm = root.find(".//body[@name='forearm']")
        tip = next((s for s in forearm.findall("site") if s.get("name") == project.data["tip"]),
                   None) if forearm is not None else None
        if tip is None or tip.get("fromto"):
            raise ValueError("传动试验要求端点位于 V2 小臂上，请先核对末端位置")
        # Inertia of a uniform 10-mm-radius test mass at tip; no new joint or contact geom.
        ball = ET.SubElement(forearm, "body", name="__studio_tip_load", pos=tip.get("pos", "0 0 0"))
        moment = .4 * mass * .01**2
        ET.SubElement(ball, "inertial", pos="0 0 0", mass=str(mass),
                      diaginertia=f"{moment} {moment} {moment}")
    return config


def approach(x, velocity, goal, dt, profile):
    """Largest velocity that can stop at goal under sampled, bounded acceleration."""
    delta = goal - x
    dv = profile["acceleration_rad_s2"] * dt
    steps = max(1, ceil((sqrt(1 + 8 * abs(delta) / (dv * dt)) - 1) / 2))
    braking = abs(delta) / (steps * dt) + (steps - 1) * dv * .5
    request = copysign(min(profile["speed_rad_s"], braking), delta)
    velocity = max(velocity - dv, min(velocity + dv, request))
    return x + velocity * dt, velocity


class OutputProfile:
    """One actuator, with full reversal travel on the output-side angle scale."""
    def __init__(self, axis, joint, config, data, dt):
        self.profile = config[axis]
        self.low, self.high = joint.minimum, joint.maximum
        self.dt = dt
        start = 3 * AXES.index(axis)
        self.memory = data.userdata[start:start+3]
        self.servo = data.ctrl[joint.actuator:joint.actuator+1]

    def reset(self):
        self.memory[:] = self.servo[0], self.servo[0], 0.

    def advance(self):
        requested, angle, speed = self.memory
        angle, speed = approach(angle, speed, requested, self.dt, self.profile)
        angle = min(self.high, max(self.low, angle))
        self.memory[1:] = angle, speed
        half = self.profile["backlash_rad"] / 2
        self.servo[0] = max(angle - half, min(angle + half, self.servo[0]))

    def state(self):
        return dict(rate_target=float(self.memory[1]), rate_velocity=float(self.memory[2]),
                    servo_target=float(self.servo[0]), lost_angle=float(self.memory[1] - self.servo[0]))


class Pinion:
    """Rigid visual assembly about the motor shaft, with zero additional model DOFs."""
    def __init__(self, model, joint, ids, pivot):
        self.q = joint.q
        self.home = float(model.qpos0[joint.q])
        self.ids = np.asarray(ids)
        self.parent = int(model.geom_bodyid[ids[0]])
        self.pivot = np.array(pivot)
        self.relative = model.geom_pos[self.ids] - self.pivot
        self.orientation = np.empty((len(ids), 3, 3))
        for item, index in enumerate(ids):
            mj.mju_quat2Mat(self.orientation[item].ravel(), model.geom_quat[index])

    def phase(self, data):
        return -RATIO * (float(data.qpos[self.q]) - self.home)

    def sync(self, data):
        phase = self.phase(data)
        c, s = cos(phase), sin(phase)
        parent = data.xmat[self.parent].reshape(3, 3)
        turn = parent @ np.array([[c, -s, 0.], [s, c, 0.], [0., 0., 1.]])
        origin = data.xpos[self.parent] + parent @ self.pivot
        data.geom_xpos[self.ids] = origin + self.relative @ turn.T
        data.geom_xmat[self.ids] = (turn @ self.orientation).reshape(-1, 9)


def pinions(model, joints):
    if not model.names.startswith(b"V2_J1_J2\0"):
        return {}
    gears = {}
    # The original V2 personal projects and archived XML have these exact visual part names.
    # The J2 drive is mounted upside down. Both phases use the parent link's positive Z.
    for axis, parent, pivot in (("J1", "base", [0., -.045, .152]),
                                ("J2", "upper", [.255, 0., -.001])):
        joint = joints.get(axis)
        if joint is None or joint.actuator is None or joint.kind != "hinge":
            continue
        if axis == "J2":
            # The A08 yoke, shaft and motor move together at all four rail holes.
            anchor = model.body_pos[model.jnt_bodyid[joint.index]]
            pivot = anchor + [-.045, 0., 0.]
        ids = []
        for suffix in ("A03_pinion16", "motor_D5", "pinion_M3x6", "pinion_index"):
            name = f"{axis}_{suffix}_visual"
            g = mj.mj_name2id(model, mj.mjtObj.mjOBJ_GEOM, name)
            if (g >= 0 and model.body(model.geom_bodyid[g]).name == parent
                    and not model.geom_contype[g] and not model.geom_conaffinity[g]):
                ids.append(g)
        if ids and model.geom(ids[0]).name == f"{axis}_A03_pinion16_visual":
            gears[axis] = Pinion(model, joint, ids, pivot)
    return gears
