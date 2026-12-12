"""外部 Python 的只计算会话。仿真秒、关节弧度、末端世界米制坐标。"""
from math import isfinite
from numbers import Integral
from itertools import islice
from pathlib import Path

__all__ = ["open_project", "advance_steps", "advance_batch", "snapshot", "freeze", "save_checkpoint"]


def open_project(path, *, checkpoint=None):
    """打开工程，也可从兼容的 .armstate 开始。现场相对路径以工程目录为基准。"""
    from .headless_session import ComputeSession
    reference=ComputeSession.load(path, render=False)
    if checkpoint is None:
        return reference
    try:
        from .checkpoint import open_checkpoint
        return open_checkpoint(reference,reference.project.root/Path(checkpoint))
    finally:
        reference.close()


def save_checkpoint(session, path):
    """把当前完整动力学现场保存到新文件，已存在的文件保持原样。返回实际输出路径。"""
    from .checkpoint import capture
    from .project import atomic_write
    _local(session)
    dest=Path(path).expanduser().absolute()
    atomic_write(dest,capture(session),overwrite=False)
    return dest


def _local(session):
    from .control import Session
    if not isinstance(session, Session):
        raise TypeError("需要本地 Session；外部程序用 open_project(...) 打开工程，"
                        "工作台脚本用 arm.joints()、arm.pose()、arm.wait() 或 arm.configuration_segment()")
    return session.engine


def advance_steps(session, steps=1):
    """在现场所属线程同步推进非负整数个物理步，暂停时也可调用。"""
    advance_batch(session, steps)


def advance_batch(session, steps, *, cancelled=None):
    """返回已完成物理步数。每步前检查 Event 或取消函数，停止后保留已完成的现场。"""
    _local(session)
    if isinstance(steps, bool) or not isinstance(steps, Integral) or steps < 0:
        raise ValueError("steps 须为非负整数物理步数")
    stop = cancelled if callable(cancelled) else getattr(cancelled,"is_set",None)
    if cancelled is not None and not callable(stop):
        raise TypeError("cancelled 须为 Event 或无参数的取消函数")
    for i in range(steps):
        if stop is not None and stop():
            return i
        session.step()
    return int(steps)


def snapshot(session, names=("J1", "J2")):
    """一次读取两轴反馈和末端。返回可直接交给 json.dumps 的独立字典。"""
    if (not isinstance(names, (list,tuple)) or len(names) != 2
            or not all(isinstance(name,str) for name in names) or names[0] == names[1]):
        raise ValueError("names 须含两个不同的转轴名称")
    engine = _local(session)
    data = engine.data
    angles = {}
    for name in names:
        axis = engine._joints.get(name)
        if axis is None or axis.kind != "hinge":
            hinges = "、".join(n for n,j in engine._joints.items() if j.kind == "hinge")
            raise ValueError(f"工程中没有转轴 {name!r}。可选转轴为 {hinges or '无'}")
        angles[name] = float(data.qpos[axis.q])
    time_s = float(data.time)
    tip_world_m = data.site_xpos[engine._tip].tolist()
    if not all(isfinite(v) for v in (time_s, *angles.values(), *tip_world_m)):
        raise ValueError("现场含非有限反馈，无法生成 JSON 快照")
    return {"time_s": time_s, "joints_rad": angles, "tip_world_m": tip_world_m}


def freeze(session, names=None):
    """冻结当前模型、关节和场景，返回可反复查询 point / line / grid 的 ConfigurationSpace。"""
    from .configuration_space import ConfigurationSpace
    _local(session)
    if names is not None:
        try:
            axes = tuple(islice(names,3))
        except TypeError:
            axes = ()
        if (isinstance(names,(str,bytes,set,frozenset)) or len(axes)!=2 or
                not all(isinstance(n,str) and n for n in axes) or axes[0]==axes[1]):
            raise ValueError("names 须按顺序给出两个不同的主动转轴名称")
        names = axes
    return ConfigurationSpace.from_session(session, names)
