"""本地手柄快照读取与项目脚本的仿真关节点动。"""
from dataclasses import dataclass
from math import copysign, isfinite
from time import monotonic, sleep

from .gamepad_exchange import AXES, MAX_AGE_NS, SnapshotReader, snapshot_time_ns
from .gamepad_trace import LiveFeedback


@dataclass(frozen=True)
class InputState:
    session: str
    seq: int
    mono_ns: int
    enable: bool
    phase: str
    axes: dict
    dt: float


class GamepadInput:
    def __init__(self, path="input/gamepad-state.json", *, axes, deadzone=.15):
        self.axes = tuple(axes)
        if not self.axes or len(set(self.axes)) != len(self.axes) or not set(self.axes)<=set(AXES):
            raise ValueError("请明确选择不重复的手柄轴：" + ", ".join(AXES))
        if not isfinite(deadzone) or not 0 <= deadzone < 1:
            raise ValueError("死区须在 [0, 1) 内")
        self.deadzone = deadzone
        self.reader = SnapshotReader(path)
        self.phase = "neutral"
        self.error = None

    def read(self):
        if self.error:
            raise ValueError(self.error)
        previous = self.reader.previous
        try:
            frame = self.reader.read()
        except ValueError as exc:
            self.phase = "off"
            self.error = str(exc)
            raise
        axes = {}
        for name in self.axes:
            value = frame.axes.get(name, 0.)
            outside = max(0., abs(value)-self.deadzone)
            axes[name] = copysign(outside/(1.-self.deadzone), value)
        was_active = self.phase=="active"
        if not frame.enable:
            self.phase = "neutral" if any(axes.values()) else "ready"
        elif self.phase in ("ready","active"):
            self.phase = "active"
        dt = (min(.05,(frame.mono_ns-previous.mono_ns)*1e-9)
              if was_active and self.phase=="active" and previous is not None else 0.)
        if self.phase!="active":
            axes = dict.fromkeys(self.axes,0.)
        return InputState(frame.session,frame.seq,frame.mono_ns,frame.enable,self.phase,axes,dt)


class ScriptJog:
    """宿主持有目标与回送，使 F5 就算强制结束子进程也能保持当前位置并发布关闭状态。"""
    def __init__(self,arm,path,rates,model,lead):
        if arm.trajectory_active:
            raise ValueError("已有轨迹正在执行，请先结束轨迹再开始实时点动")
        joints = arm.joints()
        self.names = [name for name,rate in rates.values()]
        if (not rates or not set(rates)<=set(AXES) or len(set(self.names))!=len(self.names)
                or any(joints.get(n,{}).get("kind")!="hinge" or joints[n]["target"] is None
                       or not isfinite(r) or r==0 for n,r in rates.values())):
            raise ValueError("请选择不同的主动转轴并指定有限非零的满杆角速度")
        if not isfinite(lead) or lead<=0:
            raise ValueError("最大领先角必须为有限正数")
        self.rates,self.lead = rates,lead
        self.moving = set()
        self.stamp = arm.command_timestamp
        self.source = None
        self.units = dict.fromkeys(self.names,"rad")
        try:
            self.reply = LiveFeedback(path,"ArmStudio",model) if path is not None else None
        except PermissionError as exc:
            raise ValueError("仿真回送文件不可写。若手柄窗口已勾选“向外部程序回送仿真状态”，"
                             "请先取消，并确认个人工程可写。") from exc

    def hold(self,arm,joints,names):
        for name in sorted(names):
            j = joints[name]
            target = max(j["minimum"],min(j["maximum"],j["value"]))
            if target != j["target"]:
                arm.set_target(name,target)
                self.stamp = arm.command_timestamp
        self.moving.difference_update(names)

    def report(self,arm,phase,note):
        if self.reply is None:
            return
        joints = arm.joints()
        positions = {n:[joints[n]["target"],joints[n]["value"]] for n in self.names}
        self.reply.sample(self.source,phase,arm.clock,positions,self.units,note)

    def update(self,arm,sample,source,note):
        if self.stamp!=arm.command_timestamp:
            self.moving.clear()
            raise ValueError("其他控制已接管，当前点动已结束")
        phase = sample.phase if sample is not None else "off"
        if sample is not None:
            age=snapshot_time_ns()-sample.mono_ns
            if not 0<=age<=MAX_AGE_NS:
                phase="off"
                reason="快照已过期" if age>MAX_AGE_NS else "快照时标超前"
                note=(f"处理输入时{reason}，源 {sample.session} 序号 {sample.seq}，"
                      f"从采样到执行 {age/1e6:.0f} ms（上限 250 ms）")
        if phase!="off":
            self.source = source
        joints = arm.joints()
        if phase!="active":
            self.hold(arm,joints,self.moving.copy())
        elif sample.dt>0:
            if (not isfinite(sample.dt) or sample.dt>.05 or set(sample.axes)!=set(self.rates)
                    or any(not isfinite(v) or abs(v)>1 for v in sample.axes.values())):
                raise ValueError("实时输入的时间或轴值无效")
            self.hold(arm,joints,{name for axis,(name,_) in self.rates.items()
                                 if name in self.moving and sample.axes[axis]==0})
            for axis,(name,rate) in self.rates.items():
                if not sample.axes[axis]:
                    continue
                j = joints[name]
                origin = j["target"] if name in self.moving else j["value"]
                requested = origin+rate*sample.axes[axis]*sample.dt
                target = max(j["value"]-self.lead,min(j["value"]+self.lead,requested))
                target = max(j["minimum"],min(j["maximum"],target))
                if target != j["target"]:
                    arm.set_target(name,target)
                    self.stamp = arm.command_timestamp
                self.moving.add(name)
        self.report(arm,phase,note)
        return phase,note

    def close(self,arm):
        try:
            if self.stamp==arm.command_timestamp and arm.status!="error":
                self.hold(arm,arm.joints(),self.moving.copy())
            self.report(arm,"closed","点动结束")
        finally:
            if self.reply is not None:
                self.reply.close()


def run_joint_jog(arm, path, rates, *, duration, model, lead=.04, period=.02, stop_on_loss=False, feedback=True):
    """用外部快照点动转轴。rates 是 {输入轴: (关节, 满杆 rad/s)}，duration 是墙钟秒。"""
    if not all(isfinite(v) and v>0 for v in (duration,period)) or period>.10:
        raise ValueError("时长必须为有限正数，轮询间隔须在 0 至 0.1 秒之间")
    pad = GamepadInput(path,axes=rates)
    previous = None
    end = monotonic()+duration
    print(f"读取 {path}；松开使能并回中后点动。",flush=True)
    host_advances = arm.begin_live_jog(str(path) if feedback else None,rates,model,lead)
    try:
        while monotonic()<end:
            next_read = monotonic()+period
            try:
                sample = pad.read()
            except ValueError as exc:
                sample,note = None,str(exc)
            else:
                note = {"neutral":"松开使能并回中","ready":"已回中","active":"使能点动"}[sample.phase]
            phase,note = arm.update_live_jog(sample,pad.reader.previous,note)
            if phase=="off":
                if stop_on_loss:
                    print(f"手柄输入已停止：{note}。请恢复稳定发布，松开使能并回中，重新按 F5 或从终端重启脚本，再按住使能。",flush=True)
                    break
                pad = GamepadInput(path,axes=rates)
            if phase!=previous:
                if sample is not None:
                    print(f"{phase}　源 {sample.session}　序号 {sample.seq}　使能 {sample.enable} · {note}",flush=True)
                else:
                    print(f"{phase} · {note}",flush=True)
                previous = phase
            if not host_advances:
                arm.wait(period)
            # 批处理积分可能提前结束。给发布器留下墙钟时间，超时后也不补发旧输入。
            sleep(max(0.,next_read-monotonic()))
    except KeyboardInterrupt:
        print("终端已中止点动",flush=True)
    finally:
        arm.end_live_jog()
