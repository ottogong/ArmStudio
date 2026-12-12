"""手动/手柄示教。位姿用于查看，导出程序只发送已记录的驱动目标。"""
from datetime import datetime
import json
from math import isfinite
from pathlib import Path
import re

import mujoco as mj
import numpy as np

from .motion_replay import _pack, motion_sample, start_metadata


def write_event(stream, clock, kind, **fields):
    stream.write(json.dumps(dict(t=round(clock, 8), event=kind, **fields),
                            ensure_ascii=False, allow_nan=False) + "\n")
    stream.flush()


def sample_fields(session):
    state = session.state()
    fields = {key: state[key] for key in ("joints", "tip", "objects", "contacts", "status", "error")}
    return dict(fields, sensors=session.sensors(), **motion_sample(session.engine))


def _can_start_from_reset(session):
    model, data = session.engine.model, session.engine.data
    return (session.clock == data.time == 0 and session.status != "error"
            and np.array_equal(data.qpos, model.qpos0) and not np.any(data.qvel)
            and not np.any(data.act) and not np.any(data.qacc_warmstart))


class TeachRecorder:
    def __init__(self, session):
        self.session = session
        self.last_record = self._stream = None

    @property
    def active(self):
        return self._stream is not None

    def _event(self, kind, **fields):
        write_event(self._stream, self.session.clock, kind, **fields)

    def start(self):
        if self.active:
            raise RuntimeError("示教正在记录")
        arm = self.session
        folder = arm.project.root / "runs"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / datetime.now().strftime("teach-%Y%m%d-%H%M%S-%f.jsonl")
        motion = start_metadata(arm.engine, path)
        baseline = {k:j["target"] for k,j in arm.joints().items() if j["target"] is not None}
        self._previous = baseline.copy()
        reproducible = bool(_can_start_from_reset(arm))
        origin = round(arm.clock/arm.dt)
        teach = dict(version=1, dt=arm.dt, origin_tick=origin, initial_targets=baseline,
                     reproducible=reproducible, reason="" if reproducible else
                     "记录从已运行或已改变的物理状态开始；初始速度、自由物体和接触历史不能由关节目标恢复。")
        self._stream = path.open("x", encoding="utf8")
        try:
            self._event("start", source="teach", script="手动与手柄示教", teach=teach, **motion)
            self._event("sample", **sample_fields(arm))
        except BaseException:
            self._stream.close()
            self._stream = None
            path.unlink(missing_ok=True)
            raise
        self._next_sample = arm.clock+.05
        self.last_record = path
        return path

    def target(self, name, value):
        if not self.active:
            return
        value = float(value)
        if self._previous.get(name) == value:
            # 带速率规划的轴显式保持反馈角时会清空待执行速度，即使请求角没有改变。
            engine = self.session.engine
            if name not in getattr(engine, "_profiles", {}):
                return
            joint = engine._joints[name]
            actual = float(engine.data.qpos[joint.q])
            if value != min(joint.maximum, max(joint.minimum, actual)):
                return
        self._event("target", tick=round(self.session.clock/self.session.dt), joint=name, value=value)
        self._previous[name] = value

    def step(self):
        if self.active and self.session.clock + 1e-10 >= self._next_sample:
            self._event("sample", **sample_fields(self.session))
            self._next_sample = self.session.clock+.05

    def stop(self, reason="结束示教"):
        if not self.active:
            return None
        try:
            self._event("sample", **sample_fields(self.session))
            self._event("end", tick=round(self.session.clock/self.session.dt), result=str(reason))
        finally:
            self._stream.close()
            self._stream = None
        return self.last_record


def _read_segments(path, cancelled=None):
    with Path(path).open(encoding="utf-8-sig") as stream:
        first = json.loads(stream.readline())
        if (first.get("event") != "start" or first.get("source") != "teach"
                or first.get("teach",{}).get("version") != 1):
            raise ValueError("请选择通过“示教”录制的运行记录，普通脚本日志未保存每次目标变更")
        meta = first["motion"]
        baseline = first["teach"]
        sections = []
        def section(t, config):
            return dict(start=t, end=t, config=config, commands=[], ended=False)
        current = section(first["t"], baseline)
        sections.append(current)
        for line in stream:
            if cancelled is not None and cancelled.is_set():
                raise InterruptedError("已取消读取示教记录")
            if not line.strip():
                continue
            row = json.loads(line)
            kind, t = row["event"], float(row["t"])
            if not isfinite(t):
                raise ValueError("示教记录的时间无效")
            if kind == "reset" or t < current["end"]:
                cfg = row.get("teach") or dict(baseline, origin_tick=round(t/baseline["dt"]),
                        initial_targets={}, reproducible=False, reason="此段缺少独立的复位初态记录。")
                current = section(t,cfg)
                sections.append(current)
            current["end"] = t
            if kind == "target":
                tick, key, value = row["tick"], row["joint"], row["value"]
                if (type(tick) is not int or not isinstance(key,str) or not isfinite(value)
                        or abs(tick*current["config"]["dt"]-t)>1e-7):
                    raise ValueError("示教目标的驱动名称、时间或数值无效")
                current["commands"].append((tick-current["config"]["origin_tick"],key,float(value)))
            elif kind == "end":
                current["ended"] = True
        return meta,sections


def _summary(s):
    cfg = s["config"]
    complete = bool(s["ended"])
    return dict(start=s["start"], end=s["end"], changes=len(s["commands"]),
                reproducible=complete and cfg["reproducible"], reason=cfg["reason"] if complete
                else "此记录缺少结束事件，最后一段目标与时长无法确认。")


def teach_segments(log_path):
    _,sections = _read_segments(log_path)
    return [_summary(s) for s in sections]


def export_teach(project, log_path, segment=0, name=None):
    """写入一个新的工程脚本。非复位起点保留可读指令，并在执行前说明限制。"""
    meta, sections = _read_segments(log_path)
    if type(segment) is not int or not 0 <= segment < len(sections):
        raise ValueError("选择的示教段不存在")
    s = sections[segment]
    cfg, summary = s["config"], _summary(s)
    dt = float(cfg["dt"])
    end_tick = round((s["end"]-s["start"])/dt)
    folder = project.root / "scripts"
    folder.mkdir(exist_ok=True)
    if name is None:
        stem = f"teaching_{datetime.now():%Y%m%d_%H%M%S_%f}"
    else:
        if not isinstance(name, str) or Path(name).name != name:
            raise ValueError("请输入单个 Python 脚本文件名")
        stem = name.removesuffix(".py")
        if not re.fullmatch(r"[\w-]+",stem) or Path(stem+".py").is_reserved():
            raise ValueError("脚本名请使用文字、数字、连字符或下划线")
    path = folder/(stem+".py")
    lines = ['"""根据 ArmStudio 示教中的驱动目标复演。时间按固定物理步计算。"""',
             "from studio.teach import play_targets", "",
             f"# 原记录 {Path(log_path).name!r}，第 {segment+1} 段，仿真时刻 {s['start']:g} 至 {s['end']:g} s。",
             f"MODEL_SHA256 = {meta['sha256']!r}", f"MUJOCO_VERSION = {meta['mujoco']!r}",
             f"STEP_S = {dt!r}", f"END_TICK = {end_tick}", f"INITIAL_TARGETS = {cfg['initial_targets']!r}",
             "# 各行依次给出相对起点的物理步、关节名称与原始目标值（rad 或 m）。", "CHANGES = ["]
    lines.extend(f"    ({tick}, {joint!r}, {value!r}),  # {tick*dt:.8g} s"
                 for tick,joint,value in s["commands"])
    lines.extend(["]", ""])
    if summary["reproducible"]:
        lines.append("play_targets(arm, MODEL_SHA256, MUJOCO_VERSION, STEP_S, INITIAL_TARGETS, CHANGES, END_TICK)")
    else:
        lines.extend(["# 此段用于阅读原始目标；可打开原日志观看现场状态。",
                      f"raise RuntimeError({summary['reason']!r})"])
    relative = path.relative_to(project.root).as_posix()
    if relative in project.data["scripts"]:
        raise FileExistsError(f"工程已有脚本 {relative}")
    with path.open("x",encoding="utf8") as stream:
        try:
            stream.write("\n".join(lines)+"\n")
        except BaseException:
            stream.close()
            path.unlink(missing_ok=True)
            raise
    project.data["scripts"].append(relative)
    try:
        project.save()
    except BaseException:
        project.data["scripts"].remove(relative)
        path.unlink(missing_ok=True)
        raise
    return path


def _reset_for_playback(session, digest, version, dt, initial):
    # 比较本次编译使用的源字节，场景和位置传感器均已纳入指纹。
    engine = session.engine
    if engine._motion_archive is None:
        engine._motion_archive = _pack(engine._recording_files)
    if engine._motion_archive[0] != digest or version != mj.__version__ or dt != session.dt:
        raise ValueError("当前模型、MuJoCo 版本或步长与示教记录不同，无法从同一初态重演")
    joints = session.joints()
    if set(initial) != {name for name,j in joints.items() if j["target"] is not None}:
        raise ValueError("示教的可驱动关节与当前模型不相符")
    for name,value in initial.items():
        if not joints[name]["minimum"] <= value <= joints[name]["maximum"]:
            raise ValueError(f"示教初始目标超出 {name} 限位")
    session.reset()
    for name, value in initial.items():
        session.set_target(name,value)


def _play_steps(session, begin, end, commands):
    if (type(begin) is not int or type(end) is not int or not 0 <= end-begin <= 25
            or round(session.clock/session.dt) != begin or session.status!="paused"):
        raise ValueError("示教复演的步数或当前时钟不符")
    i = 0
    for tick in range(begin,end+1):
        while i < len(commands) and commands[i][0] == tick:
            _,name,value = commands[i]
            session.set_target(name,value)
            i += 1
        if tick < end:
            session.step()
    if i != len(commands):
        raise ValueError("示教目标未按物理时钟排序")


def play_targets(arm, digest, version, dt, initial, changes, end_tick):
    """按原始工况复位并逐步发送控制目标。GUI 每次仅推进有限步数，以便中止。"""
    if (type(end_tick) is not int or end_tick < 0 or not isfinite(dt) or dt<=0):
        raise ValueError("示教时长或步长无效")
    previous = 0
    for tick,name,value in changes:
        if type(tick) is not int or not previous <= tick <= end_tick or name not in initial or not isfinite(value):
            raise ValueError("示教指令超出时序或关节范围")
        previous = tick
    remote = hasattr(arm, "_call")
    if remote:
        arm._call("teach_reset",digest,version,dt,initial)
    else:
        _reset_for_playback(arm,digest,version,dt,initial)
    begin = i = 0
    batch = min(25, max(1, round(.032/dt)))
    while True:
        end = min(begin+batch,end_tick)
        first = i
        while i < len(changes) and changes[i][0] <= end:
            i += 1
        commands = changes[first:i]
        if remote:
            arm._call("teach_steps",begin,end,commands)
        else:
            _play_steps(arm,begin,end,commands)
        if end == end_tick:
            return
        begin = end
