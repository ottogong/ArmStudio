"""项目仪器配置及其确定性的采样模型。所有安装位姿均相对于挂载体。"""

from math import floor, isfinite, radians, tan, tau
from numbers import Real
import xml.etree.ElementTree as ET

import numpy as np


def _scalar(value, field):
    if isinstance(value, bool) or not isinstance(value, Real) or not isfinite(value):
        raise ValueError(f"{field} 需要有限数")
    return float(value)


def _vector(value, count, field):
    if not isinstance(value, (list, tuple)) or len(value) != count:
        raise ValueError(f"{field} 需要 {count} 个数")
    return [_scalar(v, field) for v in value]


def _entries(items, label, allowed):
    if not isinstance(items, list):
        raise ValueError(f"{label} 配置必须为列表")
    names = set()
    for item in items:
        if not isinstance(item, dict):
            raise ValueError(f"{label} 列表项必须为对象")
        name = item.get("name")
        if not isinstance(name, str) or not name.strip() or name != name.strip() or name in names:
            raise ValueError(f"{label} 的名称无效或重复：{name}")
        extra = item.keys() - allowed
        if extra:
            raise ValueError(f"{label} {name} 有未知字段：{', '.join(sorted(extra))}")
        names.add(name)
        yield name, item


def instrument_config(project, robot_root=None):
    """生成及校验完整配置。省略 cameras/sensors 各自启用自动模式，空列表禁用。"""
    data = project.data
    if robot_root is None:
        robot_root = ET.parse(project.root / data["robot"]).getroot()
    world = robot_root.find("worldbody")
    bodies = {b.get("name") for b in world.iter("body")}
    joints = {j.get("name"): j.get("type", "hinge") for j in world.iter("joint")}
    dt = _scalar(data["timestep"], "timestep")
    if dt <= 0:
        raise ValueError("时间步必须为正")
    frequency = min(100., 1 / dt)
    table = next((o for o in data["scene"] if o["kind"] == "table"), None)
    if table is not None:
        x, y, z = table["pos"]
        sx, sy, sz = table["size"]
        z += .5*sz + .05 + 1.10 * max(sx * 480/640, sy) / (2*tan(radians(24)))
    else:
        x, y, z = data["base"]["pos"]
        z += .7
    default_camera = dict(name="overhead", mount="world", pos=[x,y,z], quat=[1,0,0,0],
                          width=640, height=480, fovy_deg=48.)
    cameras = []
    for name, item in _entries(data.get("cameras", [default_camera]), "相机", set(default_camera)):
        mount = item.get("mount", "world")
        if not isinstance(mount, str) or (mount != "world" and mount not in bodies):
            raise ValueError(f"相机 {name} 的挂载体 {mount} 不存在，请重选连杆、world 或恢复自动相机")
        pos = _vector(item.get("pos"), 3, f"{name}.pos")
        quat = _vector(item.get("quat", [1,0,0,0]), 4, f"{name}.quat")
        norm = float(np.linalg.norm(quat))
        if not isfinite(norm) or norm < 1e-10:
            raise ValueError(f"{name}.quat 必须为非零四元数")
        width, height = item.get("width", 640), item.get("height", 480)
        if type(width) is not int or type(height) is not int or not (16 <= width <= 1920 and 16 <= height <= 1080):
            raise ValueError(f"{name} 宽度必须为 16 至 1920，高度必须为 16 至 1080 的整数像素")
        fovy = _scalar(item.get("fovy_deg", 48.), f"{name}.fovy_deg")
        if not 1. <= fovy <= 175.:
            raise ValueError(f"{name} 的垂直视场须在 1 至 175 度")
        cameras.append(dict(name=name, mount=mount, pos=pos, quat=[v/norm for v in quat],
                            width=width, height=height, fovy_deg=fovy))

    defaults = [dict(name=f"{joint}_{kind}", joint=joint, kind=kind) for joint in joints
                for kind in ("position", "velocity")]
    sensors = []
    fields = {"name", "joint", "kind", "bias", "resolution", "rate_hz", "bits", "direction"}
    for name, item in _entries(data.get("sensors", defaults), "传感器", fields):
        joint, kind = item.get("joint"), item.get("kind", "position")
        if joint not in joints:
            raise ValueError(f"传感器 {name} 引用的关节 {joint} 不存在，请绑定新关节或恢复自动传感器")
        if kind not in ("position", "velocity"):
            raise ValueError(f"{name}.kind 需要 position 或 velocity")
        bias = _scalar(item.get("bias", 0.), f"{name}.bias")
        resolution = _scalar(item.get("resolution", 0.), f"{name}.resolution")
        rate = _scalar(item.get("rate_hz", frequency), f"{name}.rate_hz")
        if resolution < 0 or not 0 < rate <= (1. / dt):
            raise ValueError(f"{name} 的分辨率应 ≥ 0，采样频率应在 (0, {1/dt:g}] Hz")
        config = dict(name=name, joint=joint, kind=kind, bias=bias, resolution=resolution, rate_hz=rate)
        if "bits" in item:
            bits = item["bits"]
            direction = item.get("direction", 1)
            if kind != "position" or joints[joint] != "hinge":
                raise ValueError(f"{name} 单圈角码仅适用于旋转关节的位置传感器")
            if type(bits) is not int or not 1 <= bits <= 24:
                raise ValueError(f"{name}.bits 必须为 1 至 24 的整数")
            if type(direction) is not int or direction not in (-1, 1):
                raise ValueError(f"{name}.direction 必须为 +1 或 -1")
            if resolution != 0:
                raise ValueError(f"{name} 单圈角码的分辨率由 bits 决定，请将 resolution 设置为 0")
            config.update(bits=bits, direction=direction)
        elif "direction" in item:
            raise ValueError(f"{name} 只有启用 bits 后才能设置单圈编码方向")
        sensors.append(config)
    return cameras, sensors


def attach_instruments(root, world, cameras, sensors):
    bodies = {b.get("name"): b for b in world.iter("body")}
    for c in cameras:
        parent = world if c["mount"] == "world" else bodies[c["mount"]]
        ET.SubElement(parent, "camera", name=c["name"], mode="fixed", ipd="0", fovy=str(c["fovy_deg"]),
                      resolution=f"{c['width']} {c['height']}", pos=" ".join(map(str, c["pos"])),
                      quat=" ".join(map(str, c["quat"])))
    if sensors:
        node = ET.SubElement(root, "sensor")
        for s in sensors:
            tag = "jointpos" if s["kind"] == "position" else "jointvel"
            ET.SubElement(node, tag, name=s["name"], joint=s["joint"])


class EncoderBank:
    """按时间步读取原生 jointpos/jointvel，在配置的采样窗口之间保持上次读数。"""
    def __init__(self, configs, model, joints):
        self.readers = []
        for s in configs:
            sid = model.sensor(s["name"]).id
            base = "rad" if joints[s["joint"]].kind == "hinge" else "m"
            unit = base + "/s" if s["kind"] == "velocity" else base
            self.readers.append((s, int(model.sensor_adr[sid]), unit))
        self.reset()

    def reset(self):
        self.readings = {}
        self.next_tick = [0] * len(self.readers)

    def sample(self, data):
        t = float(data.time)
        for i, (s, address, unit) in enumerate(self.readers):
            # 相位锁定在 t=0；非整周期取达到该采样时刻的首个物理步。
            tick = floor(t * s["rate_hz"] + 1e-10)
            if tick < self.next_tick[i]:
                continue
            position_or_speed = float(data.sensordata[address])
            reading = dict(s, time=t, unit=unit)
            if "bits" in s:
                levels = 1 << s["bits"]
                phase = (s["direction"] * position_or_speed + s["bias"]) % tau
                # 相邻码中心的中点向递增码舍入；最后一个码的上边界回到零。
                count = floor(phase * levels / tau + .5) % levels
                reading.update(raw_count=count, value=count * tau / levels)
            else:
                value = position_or_speed + s["bias"]
                if s["resolution"]:
                    value = round(value / s["resolution"]) * s["resolution"]
                reading["value"] = value
            self.readings[s["name"]] = reading
            self.next_tick[i] = tick + 1

    def snapshot(self):
        return {name: reading.copy() for name, reading in self.readings.items()}


def camera_to_world(data, i):
    to_world = np.eye(4)
    # MuJoCo 相机 +Y 向上、-Z 向前；OpenCV +Y 向下、+Z 向前。
    to_world[:3,:3] = data.cam_xmat[i].reshape(3,3) @ np.diag([1.,-1.,-1.])
    to_world[:3,3] = data.cam_xpos[i]
    return to_world


def camera_metadata(camera, model, data):
    to_world = camera_to_world(data, model.camera(camera["name"]).id)
    h, w = camera["height"], camera["width"]
    f = h / (2*tan(radians(camera["fovy_deg"])*.5))
    return dict(name=camera["name"], time=float(data.time),
                K=[[f,0.,(w-1)/2],[0.,f,(h-1)/2],[0.,0.,1.]],
                T_world_camera=to_world.tolist(), T_camera_world=np.linalg.inv(to_world).tolist())
