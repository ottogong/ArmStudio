"""只读 XInput 输入及按仿真时钟积分的关节点动控制。"""
import ctypes as ct
from dataclasses import dataclass, field
from math import copysign, isfinite
import sys

from .gamepad_exchange import AXES
from .gamepad_world import WorldJog


@dataclass
class PadState:
    axes: dict = field(default_factory=dict)
    enable: bool = False


class _Pad(ct.Structure):
    _fields_ = [("buttons", ct.c_uint16), ("lt", ct.c_uint8), ("rt", ct.c_uint8),
                ("lx", ct.c_int16), ("ly", ct.c_int16), ("rx", ct.c_int16), ("ry", ct.c_int16)]


class _State(ct.Structure):
    _fields_ = [("packet", ct.c_uint32), ("pad", _Pad)]


class _Capabilities(ct.Structure):
    _fields_ = [("type", ct.c_uint8), ("subtype", ct.c_uint8), ("flags", ct.c_uint16),
                ("pad", _Pad), ("vibration", ct.c_uint16 * 2)]


def decode(sample):
    def signed(raw):
        return raw / (32768 if raw < 0 else 32767)
    axes = {key: signed(getattr(sample, key.lower())) for key in AXES[:4]}
    axes["RT-LT"] = (sample.rt - sample.lt) / 255
    return PadState(axes, bool(sample.buttons & 0x0100))


class XInput:
    def __init__(self):
        self.dll = None
        if sys.platform == "win32":
            for name in ("xinput1_4.dll", "xinput9_1_0.dll"):
                try:
                    dll = ct.WinDLL(name, winmode=0x800)  # LOAD_LIBRARY_SEARCH_SYSTEM32
                except OSError:
                    continue
                dll.XInputGetState.argtypes = [ct.c_uint32, ct.POINTER(_State)]
                dll.XInputGetState.restype = ct.c_uint32
                dll.XInputGetCapabilities.argtypes = [ct.c_uint32, ct.c_uint32, ct.POINTER(_Capabilities)]
                dll.XInputGetCapabilities.restype = ct.c_uint32
                self.dll = dll
                break

    def devices(self):
        if self.dll is None:
            return []
        return [index for index in range(4)
                if self.dll.XInputGetCapabilities(index, 1, ct.byref(_Capabilities())) == 0]

    def read(self, index):
        data = _State()
        if self.dll is None or self.dll.XInputGetState(index, ct.byref(data)) != 0:
            return None
        return decode(data.pad)


@dataclass(frozen=True)
class Binding:
    axis: str
    joint: str
    rate: float
    inverse: bool = False


def driven(joints):
    return {name: joint for name, joint in joints.items()
            if joint["target"] is not None and joint["kind"] in ("hinge", "slide")}


def default_bindings(joints):
    return [Binding(axis, name, .8 if joint["kind"] == "hinge" else .012)
            for axis, (name, joint) in zip(AXES, driven(joints).items())]


def validate(bindings, joints, deadzone):
    if not isfinite(deadzone) or not 0 <= deadzone < 1:
        raise ValueError("死区须在 [0, 1) 范围内")
    if not bindings:
        raise ValueError("请至少绑定一个有驱动的关节")
    eligible = driven(joints)
    if len(set(b.joint for b in bindings)) != len(bindings) or len(set(b.axis for b in bindings)) != len(bindings):
        raise ValueError("一个输入轴和一个关节都只能绑定一次")
    for b in bindings:
        if b.axis not in AXES or b.joint not in eligible or not isfinite(b.rate) or b.rate <= 0:
            raise ValueError(f"绑定无效，请检查 {b.axis} → {b.joint} 的关节及速率")


class Jog:
    def __init__(self, session):
        self.session = session
        self.phase = "off"
        self.reason = "已停用"
        self.bindings = []
        self.axes = {}
        self.world = None
        self.moving = set()
        self.stamp = None

    def arm(self, bindings, deadzone, busy=False, world=None):
        if self.phase != "off":
            raise ValueError("请先停用手柄")
        if busy or self.session.trajectory_active:
            raise ValueError("脚本或轨迹正在运行")
        joints = self.session.joints()
        if world is not None:
            motion = WorldJog(self.session.engine, world, joints)
            bindings = [Binding(world.jaw_axis, world.jaw_joint, world.jaw_rate)] if world.jaw_joint else []
            if not isfinite(deadzone) or not 0 <= deadzone < 1:
                raise ValueError("死区须在 [0, 1) 范围内")
        else:
            validate(bindings, joints, deadzone)
            motion = None
        self.session.start()
        self.world = motion
        self.bindings, self.deadzone = list(bindings), deadzone
        self.input_axes = [b.axis for b in self.bindings] + (list(world.xyz) if motion else [])
        self.stamp, self.clock = self.session.command_timestamp, self.session.clock
        self.phase, self.reason = "neutral", "请松开使能键并将摇杆回中"

    def _hold(self, names, joints):
        for name in names:
            j = joints[name]
            value = min(j["maximum"], max(j["minimum"], j["value"]))
            if value != j["target"]:
                self.session.set_target(name, value)
        self.stamp = self.session.command_timestamp
        self.moving.difference_update(names)

    def release(self, reason="已停用", hold=True):
        if (hold and self.moving and not self.session.trajectory_active
                and self.session.command_timestamp == self.stamp and self.session.status != "error"):
            self._hold(self.moving.copy(), self.session.joints())
        self.moving.clear()
        self.axes = {}
        self.phase, self.reason = "off", reason

    def poll(self, sample, busy=False, *, edge_only=False):
        if self.phase == "off":
            return
        s = self.session
        if busy or s.trajectory_active or s.command_timestamp != self.stamp:
            self.release("脚本、轨迹或其他控制已接管", hold=False)
            return
        if s.status != "running":
            self.release("仿真已暂停或停止")
            return
        if sample is None:
            self.release("设备已断开，重新连接后请手动启用")
            return
        # Several tape edges can arrive at one physics boundary. Apply each
        # enable/release in order, reserving this tick's motion for the last input.
        dt = 0. if edge_only else min(.1, max(0., s.clock - self.clock))
        if not edge_only:
            self.clock = s.clock
        axes = {}
        for axis in self.input_axes:
            v = float(sample.axes.get(axis, 0.))
            if not isfinite(v) or abs(v) > 1:
                self.release("输入值超出 [-1, 1]，已释放")
                return
            axes[axis] = copysign(max(abs(v) - self.deadzone, 0.) / (1. - self.deadzone), v)
        self.axes = axes
        centered = not any(axes.values())
        if self.phase == "neutral":
            if centered and not sample.enable:
                self.phase, self.reason = "ready", "已就绪，按住使能键点动"
            return
        if not sample.enable:
            if self.moving:
                self._hold(self.moving.copy(), s.joints())
            if self.phase == "active" or not centered:
                self.phase, self.reason = "neutral", "请松开使能键并将摇杆回中"
            return
        self.phase, self.reason = "active", "使能键按下"
        if not self.moving and (centered or dt == 0):
            return
        joints = s.joints()
        if self.world is not None:
            if any(axes[a] for a in self.world.mapping.xyz):
                try:
                    targets = self.world.targets(axes, dt, joints, self.moving)
                except (ValueError, ArithmeticError) as exc:
                    self.release(f"{exc}。手柄已释放。")
                    return
                for name, value in targets.items():
                    s.set_target(name, value)
                    self.stamp = s.command_timestamp
                    self.moving.add(name)
            else:
                self._hold(self.moving.intersection(self.world.names), joints)
        for b in self.bindings:
            j = joints[b.joint]
            axis = axes[b.axis]
            if not axis:
                if b.joint in self.moving:
                    self._hold({b.joint}, joints)
                continue
            if dt == 0:
                continue
            origin = j["target"] if b.joint in self.moving else j["value"]
            goal = origin + axis * (-b.rate if b.inverse else b.rate) * dt
            goal = min(j["maximum"], max(j["minimum"], goal))
            if j["target"] != goal:
                s.set_target(b.joint, goal)
                self.stamp = s.command_timestamp
            self.moving.add(b.joint)
