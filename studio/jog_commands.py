"""点动的纯输入处理与目标计算。调用端保留自己的使能、时基和控制权。"""
from math import copysign, isfinite


def filtered_axes(sample, axes, deadzone):
    if not 0 <= deadzone < 1:
        raise ValueError("死区须在 [0, 1) 内")
    result = {}
    for name in axes:
        value = float(sample.get(name, 0.))
        if not isfinite(value) or abs(value) > 1:
            raise ValueError(f"{name} 输入须在 [-1,1]")
        result[name] = copysign(max(abs(value) - deadzone, 0.) / (1. - deadzone), value)
    return result


def joint_target(joint, moving, axis, rate, dt, lead=None):
    origin = joint["target"] if moving else joint["value"]
    goal = origin + axis * rate * dt
    if lead is not None:
        goal = max(joint["value"]-lead, min(joint["value"]+lead, goal))
    return min(joint["maximum"], max(joint["minimum"], goal))
