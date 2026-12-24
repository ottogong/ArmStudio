"""MuJoCo 后端。单一所有者负责步进与绘图，脚本通过控制器提交命令。"""
from collections import deque
from copy import copy, deepcopy
from dataclasses import dataclass
import json
import os
from math import cos, isfinite, radians, sin
from numbers import Real
from pathlib import Path
from typing import Protocol
import xml.etree.ElementTree as ET

import mujoco as mj
import numpy as np

from .instruments import EncoderBank, attach_instruments, camera_metadata, instrument_config
from .drive_load import DriveMeter
from .frames import frame_bindings, take_snapshot
from .viewport_rects import _vector
from .viewport_raster import resize_region
from . import transmission


# NumPy 标量与 pybind 枚举的反向相等比较在 Linux 可与正向不同，容器统一按整数编号查询。
_SCALAR_JOINT_KINDS = {int(mj.mjtJoint.mjJNT_HINGE): "hinge", int(mj.mjtJoint.mjJNT_SLIDE): "slide"}


class Backend(Protocol):
    """时间戳和反馈从 state 取得，目标命令不会同步改写实际位置。"""
    def step(self): ...
    def prepare_reset(self, positions: dict, *, blocks: dict | None = None) -> np.ndarray: ...
    def reset(self, *, initial_qpos=None): ...
    def state(self) -> dict: ...
    def frames(self, names=None): ...
    def set_target(self, joint: str, value: float): ...
    def close(self): ...


def _section(parent, tag):
    node = parent.find(tag)
    return ET.SubElement(parent, tag) if node is None else node


def _vec(values):
    return " ".join(format(float(v), ".15g") for v in values)


def _position_actuators(model, tags=()):
    """Return scalar joint servos whose input has the same units and origin as qpos."""
    found = {}
    for a in range(model.nu):
        label = model.actuator(a).name or f"#{a}"
        tag = f"<{tags[a]}> " if a<len(tags) else ""
        joint = int(model.actuator_trnid[a,0])
        def reject(reason):
            raise ValueError(f"{tag}执行器 {label}：{reason}。请改为直接关节位置伺服，例如 "
                             '<position joint="关节名" kp="正数"/>，转轴目标为 rad、滑轴为 m。')
        if (model.actuator_trntype[a]!=mj.mjtTrn.mjTRN_JOINT or
                not np.array_equal(model.actuator_gear[a], [1,0,0,0,0,0])):
            reject("需要直接 joint 传动及单位 gear")
        name = model.joint(joint).name or f"#{joint}"
        if int(model.jnt_type[joint]) not in _SCALAR_JOINT_KINDS or not model.jnt_limited[joint]:
            reject(f"关节 {name} 需要带限位的 hinge 或 slide")
        if joint in found:
            reject(f"关节 {name} 已有执行器，每个独立位置目标只支持一个执行器")
        if (model.actuator_ctrlnum[a]!=1 or model.actuator_ctrladr[a]!=a or
                model.actuator_outnum[a]!=1 or model.actuator_plugin[a]>=0):
            reject("需要单标量位置输入和单标量输出，插件或多通道驱动需转换")
        dyn = mj.mjtDyn(model.actuator_dyntype[a])
        if dyn not in (mj.mjtDyn.mjDYN_NONE,mj.mjtDyn.mjDYN_FILTER,mj.mjtDyn.mjDYN_FILTEREXACT):
            reject(f"激活动力学 {dyn.name} 的输入不能直接作位置目标")
        if dyn!=mj.mjtDyn.mjDYN_NONE:
            tau = model.actuator_dynprm[a,0]
            if not isfinite(tau) or tau<=0 or model.actuator_actnum[a]!=1:
                reject("一阶位置滤波需要单个激活量和正的时间常数")
        gain = model.actuator_gaintype[a]
        k, gl, gv = model.actuator_gainprm[a,:3]
        constant = gain==mj.mjtGain.mjGAIN_FIXED or (gain==mj.mjtGain.mjGAIN_AFFINE and gl==0 and gv==0)
        b0, bl, bv = model.actuator_biasprm[a,:3]
        if model.actuator_biastype[a]==mj.mjtBias.mjBIAS_NONE:
            reject("直接力/力矩或无位置反馈，缺少位置误差恢复力")
        spec=int(model.actuator_ctrlspec[a])
        if spec not in (0,mj.mjtCtrlInput.mjINPUT_POS):
            category = {mj.mjtCtrlInput.mjINPUT_VEL:"速度",mj.mjtCtrlInput.mjINPUT_FF:"前馈力/力矩",
                        mj.mjtCtrlInput.mjINPUT_VOLTAGE:"电压",mj.mjtCtrlInput.mjINPUT_PRESSURE:"压力"}.get(spec,f"种类 {spec}")
            reject(f"编译后的输入为{category}通道")
        if (not constant or not isfinite(k) or k<=0 or model.actuator_biastype[a]!=mj.mjtBias.mjBIAS_AFFINE
                or b0!=0 or not np.isclose(bl,-k,rtol=1e-12,atol=0) or not isfinite(bv) or bv>0):
            reject("力律须为 kp·(目标位置−关节位置)−kv·关节速度，要求常数 kp>0、kv≥0 且无偏置")
        lo, hi = model.jnt_range[joint]
        if model.actuator_ctrllimited[a]:
            lo, hi = max(lo,model.actuator_ctrlrange[a,0]),min(hi,model.actuator_ctrlrange[a,1])
        if model.actuator_actlimited[a]:
            lo, hi = max(lo,model.actuator_actrange[a,0]),min(hi,model.actuator_actrange[a,1])
        if not (isfinite(lo) and isfinite(hi) and lo<hi):
            reject(f"关节 {name}、ctrlrange 与启用的 actrange 没有有效交集")
        found[joint] = a, float(lo), float(hi)
    followers = set()
    for i in range(model.neq):
        if model.eq_type[i]!=mj.mjtEq.mjEQ_JOINT or not model.eq_active0[i]:
            continue
        follower,master=int(model.eq_obj1id[i]),int(model.eq_obj2id[i])
        if follower in found or follower in followers or master not in found:
            name=model.joint(follower).name
            raise ValueError(f"关节 {name} 的活动 equality 需采用一个从动关节与一个独立位置驱动主关节，"
                             "请移除从动侧驱动或重复约束。")
        followers.add(follower)
    return found


def validate_robot_xml(xml_path):
    """用独立机器人本体及其同目录资源验证 MJCF 编译与位置驱动语义。"""
    model=mj.MjModel.from_xml_path(str(xml_path))
    _position_actuators(model,[a.tag for a in ET.parse(xml_path).findall("actuator/*")])


def _load_model(project):
    path = (project.root / project.data["robot"]).resolve()
    if not path.is_file():
        raise FileNotFoundError(f"缺少机器人描述 {path}，请还原文件或重新导入")
    # 与本次编译共用同一份源字节，运行中编辑磁盘文件不会改变已加载模型的归档。
    robot_name = path.relative_to(project.root.resolve()).as_posix()
    sources = {"source/" + robot_name: path.read_bytes()}
    root = ET.fromstring(sources["source/" + robot_name])
    cameras, sensors = instrument_config(project, root)
    profile = transmission.prepare(root, project)
    compiler = _section(root, "compiler")
    compiler.set("fusestatic", "false")
    assets, asset_names = {}, {}
    asset_root = _section(root, "asset")
    for i, item in enumerate(asset_root):
        filename = item.get("file")
        if filename:
            key = "meshdir" if item.tag == "mesh" else "texturedir"
            directory = compiler.get(key, compiler.get("assetdir", ""))
            source = (path.parent / directory / filename).resolve()
            if not source.is_relative_to(project.root.resolve()):
                raise ValueError(f"请将资源导入项目文件夹：{filename}")
            if not source.is_file():
                raise FileNotFoundError(f"缺少资源 {source}，请按此路径补齐或重新导入")
            unique = f"resource_{i}{source.suffix}"
            assets[unique] = source.read_bytes()
            asset_names[unique] = "source/" + source.relative_to(project.root.resolve()).as_posix()
            sources[asset_names[unique]] = assets[unique]
            item.set("name", item.get("name", source.stem))
            item.set("file", unique)
    for key in ("meshdir", "texturedir", "assetdir"):
        compiler.attrib.pop(key, None)
    # 将场景姿态统一转换为四元数，独立于导入 MJCF 的角度/旋转顺序。
    def orientation(angles):
        quat = np.empty(4)
        mj.mju_euler2Quat(quat, np.asarray(angles, dtype=float), "xyz")
        return _vec(quat)

    world = _section(root, "worldbody")
    base = project.data["base"]
    mount = ET.Element("body", name="__studio_mount", pos=_vec(base["pos"]), quat=orientation(base["euler"]))
    for child in list(world):
        mount.append(child)
        world.remove(child)
    world.append(mount)
    attach_instruments(root, world, cameras, sensors)
    for obj in project.data["scene"]:
        name, kind = obj["name"], obj["kind"]
        size = np.asarray(obj["size"], dtype=float)
        if size.shape != (3,) or not np.isfinite(size).all() or min(size) <= 0:
            raise ValueError(f"{name} 的三边尺寸必须为正的有限米数")
        body = ET.SubElement(world, "body", name=f"__scene_{name}", pos=_vec(obj["pos"]),
                             quat=orientation(obj["euler"]))
        if kind == "block":
            ET.SubElement(body, "freejoint")
            if float(obj["mass"]) <= 0:
                raise ValueError(f"{name} 的质量必须大于零")
        geom = ET.SubElement(body, "geom", name=name, type="box", size=_vec(size / 2),
                             rgba=_vec(obj["rgba"]), friction=_vec([obj["friction"], .005, .0001]),
                             group="0", contype="1", conaffinity="1")
        if kind == "block":
            geom.set("mass", str(obj["mass"]))
        elif kind == "target":
            geom.attrib.update(contype="0", conaffinity="0", group="2")
        elif kind not in ("table", "obstacle"):
            raise ValueError(f"未知场景对象类型 {kind}")
    ET.SubElement(world, "light", pos=".1 -.35 1.4", dir="-.15 .18 -1",
                  directional="true", diffuse=".76 .76 .76", ambient=".18 .18 .18")
    if not any(t.get("type") == "skybox" for t in asset_root.findall("texture")):
        ET.SubElement(asset_root, "texture", type="skybox", builtin="gradient",
                      rgb1=".23 .30 .36", rgb2=".075 .10 .14", width="64", height="384")
    visual = _section(root, "visual")
    _section(visual, "global").attrib.update(
        offwidth=str(max([1024, *(c["width"] for c in cameras)])),
        offheight=str(max([1024, *(c["height"] for c in cameras)])))
    timestep = float(project.data["timestep"])
    if not isfinite(timestep) or timestep <= 0:
        raise ValueError("固定步长必须为正的有限数")
    option = _section(root, "option")
    option.set("timestep", str(timestep))
    option.set("integrator", "implicitfast")
    compiled_xml = ET.tostring(root, encoding="unicode")
    model = mj.MjModel.from_xml_string(compiled_xml, assets=assets)
    manifest = {key: project.data[key] for key in ("tip", "base", "scene", "timestep")}
    if profile is not None:
        manifest["transmission"] = profile
    manifest.update(format_version=1, name="回放归档", units=dict(length="m", angle="rad", mass="kg"),
                    robot=robot_name, scripts=[], cameras=cameras, sensors=sensors)
    sources["source/project.json"] = json.dumps(manifest, ensure_ascii=False, sort_keys=True,
                                                allow_nan=False, separators=(",", ":")).encode()
    sources["generated/scene.xml"] = compiled_xml.encode()
    sources["generated/assets.json"] = json.dumps(asset_names, sort_keys=True).encode()
    return model, cameras, sensors, sources


@dataclass(frozen=True)
class Joint:
    index: int
    q: int
    actuator: int | None
    minimum: float
    maximum: float
    kind: str


class Engine:
    def __init__(self, project):
        self._initialize(project, _load_model(project))

    def _initialize(self, project, loaded):
        self.render_enabled=os.environ.get("ARMSTUDIO_NO_RENDER")!="1"
        self.project = project
        m, cameras, sensors, self._recording_files = loaded
        self._motion_archive = None
        self.model = m
        self._cameras = {item["name"]: item for item in cameras}
        self._camera_renderers = {}
        self._camera_snapshot = None
        self.data = mj.MjData(m)
        self._renderer = None
        self._size = None
        self._trail = deque(maxlen=160)
        self.viewport_rects = {}
        self.dead_zone = None
        self.rect_revision = 0
        self._tip = m.site(project.data["tip"]).id
        self._objects = {o["name"]: m.body("__scene_" + o["name"]).id for o in project.data["scene"]}
        kinds = {self._objects[o["name"]]: o["kind"] for o in project.data["scene"]}
        self._scene_geoms = {g: kinds[b] for g, b in enumerate(m.geom_bodyid) if b in kinds}
        self._workplane = next((m.geom(o["name"]).id for o in project.data["scene"]
                                if o["kind"] == "table" and o.get("workplane_grid") is True), None)
        self._frame_bindings = frame_bindings(m, self._objects)
        actuators = _position_actuators(m)
        self._joints = {}
        for j in range(m.njnt):
            if m.jnt_bodyid[j] in self._objects.values():
                continue
            kind = _SCALAR_JOINT_KINDS.get(int(m.jnt_type[j]))
            name = m.joint(j).name
            if not name or not kind or not m.jnt_limited[j]:
                raise ValueError(f"机器人关节 {name or j} 需要有名称、限位且类型为 hinge 或 slide")
            a, lo, hi = actuators.get(j,(None,*m.jnt_range[j]))
            if not (isfinite(lo) and isfinite(hi) and lo<hi):
                raise ValueError(f"关节 {name} 需要两端有限且递增的限位")
            self._joints[name] = Joint(j, int(m.jnt_qposadr[j]), a, float(lo), float(hi), kind)
        self._encoders = EncoderBank(sensors, m, self._joints)
        self._drive_meters = {name:DriveMeter(m,self.data,j) for name,j in self._joints.items()
                              if j.actuator is not None}
        self._pinions = transmission.pinions(m, self._joints)
        self._profiles = {}
        self.drive_config = None
        if self._pinions.keys() == set(transmission.AXES):
            self.drive_config = transmission.settings(project.data.get("transmission", {}))
            if self.drive_config["enabled"]:
                self._profiles = {
                    name: transmission.OutputProfile(name, self._joints[name], self.drive_config,
                                                     self.data, float(m.opt.timestep))
                    for name in transmission.AXES
                }
        elif m.names.startswith(b"V2_J1_J2\0") and project.data.get("transmission", {}).get("enabled"):
            raise ValueError("启用传动需要 V2 的原始肩、肘关节与小齿轮网格")
        self._bodies = []
        body = m.site_bodyid[self._tip]
        while body:
            self._bodies.append(body)
            body = m.body_parentid[body]
        self._bodies.reverse()
        self.tip_chain = [m.joint(j).name for b in self._bodies
                          for j in range(m.body_jntadr[b], m.body_jntadr[b] + m.body_jntnum[b])]
        self._coupling = {}
        for i in range(m.neq):
            if m.eq_type[i] == mj.mjtEq.mjEQ_JOINT and m.eq_active0[i]:
                follower, master = m.joint(m.eq_obj1id[i]).name, m.joint(m.eq_obj2id[i]).name
                self._coupling[follower] = (master, m.eq_data[i, :5].copy())
                if follower in self.tip_chain and master not in self.tip_chain:
                    self.tip_chain.append(master)
        # 视觉组只影响绘图。碰撞模式依据引擎实际 contype/conaffinity 分类。
        for g in range(m.ngeom):
            if not (m.geom_contype[g] or m.geom_conaffinity[g]):
                m.geom_group[g] = 2
            elif m.geom_group[g] != 3:
                m.geom_group[g] = 0
        self.reset()

    def fork(self, project):
        """复制当前求解器和已编译资源。新的 MjData、传感器、计量器与绘图上下文独立。"""
        other = Engine.__new__(Engine)
        sensors = [config for config,_,_ in self._encoders.readers]
        other._initialize(project,(copy(self.model),deepcopy(list(self._cameras.values())),
                                   deepcopy(sensors),dict(self._recording_files)))
        other.render_enabled=self.render_enabled
        try:
            mj.mj_copyData(other.data,other.model,self.data)
            other._encoders = deepcopy(self._encoders)
            for name,meter in self._drive_meters.items():
                other._drive_meters[name].restore(meter)
            other._trail=deepcopy(self._trail)
            other.viewport_rects = self.viewport_rects.copy()
            other.dead_zone = self.dead_zone
            other._sample_time=self._sample_time
            other._error=self._error
            if self._motion_archive is not None:
                digest,payload,checked=self._motion_archive
                other._motion_archive=digest,payload,checked.copy()
        except BaseException:
            other.close()
            raise
        return other

    def prepare_reset(self, positions, *, blocks=None):
        """从工程初态生成独立的 qpos，所有校验通过前不改动仿真。"""
        values = {}
        for name, raw in positions.items():
            if not isinstance(name, str) or not name:
                raise ValueError("初始关节名必须是非空字符串")
            if isinstance(raw, bool) or not isinstance(raw, Real):
                raise ValueError(f"{name} 初始位置必须是有限实数（转轴 rad，滑轴 m）")
            try:
                _, values[name] = self._target(name, raw)
            except OverflowError:
                raise ValueError(f"{name} 初始位置超出数值范围") from None
        self._add_followers(values)
        qpos = self.model.qpos0.copy()
        for name, value in values.items():
            joint = self._joints[name]
            if not joint.minimum <= value <= joint.maximum:
                raise ValueError(f"从动关节 {name} 初始位置 {value} 超出限位")
            qpos[joint.q] = value
        # 场景方块的自由关节按世界坐标存放 xyz 和 wxyz。只覆盖 XY 和偏航，Z 沿用工程初态。
        m = self.model
        for name, pose in (blocks or {}).items():
            if not isinstance(name, str) or not name.strip():
                raise ValueError("初始方块名必须是非空字符串")
            body = self._objects.get(name)
            if (body is None or self._scene_geoms.get(m.body_geomadr[body]) != "block"
                    or m.body_jntnum[body] != 1 or m.jnt_type[m.body_jntadr[body]] != int(mj.mjtJoint.mjJNT_FREE)):
                raise ValueError(f"{name} 不是可自由移动的场景方块")
            i = int(m.jnt_qposadr[m.body_jntadr[body]])
            if np.linalg.norm(qpos[i+4:i+6]) > 1e-9:
                raise ValueError(f"{name} 的初姿有倾斜，只支持水平放置的方块")
            x, y, yaw = _vector(pose, 3, f"{name} 方块位姿 (x 毫米, y 毫米, 角度)")
            half = radians(yaw) / 2
            qpos[i:i+2] = (x / 1000, y / 1000)
            qpos[i+3:i+7] = (cos(half), 0., 0., sin(half))
        return qpos

    def reset(self, *, initial_qpos=None):
        m, d = self.model, self.data
        mj.mj_resetData(m, d)
        if initial_qpos is not None:
            d.qpos[:] = initial_qpos
        for j in self._joints.values():
            if j.actuator is not None:
                a=j.actuator
                target=np.clip(d.qpos[j.q], j.minimum, j.maximum)
                d.ctrl[a]=target
                if m.actuator_actadr[a]>=0:
                    d.act[m.actuator_actadr[a]]=target
                history=int(m.actuator_history[a,0])
                if history:
                    mj.mj_initCtrlHistory(m,d,a,None,np.full((history,1),target))
        for profile in self._profiles.values():
            profile.reset()
        mj.mj_forward(m, d)
        self._sync_pinions(d)
        for meter in self._drive_meters.values():
            meter.reset()
        self._encoders.reset()
        self._encoders.sample(d)
        self._trail.clear()
        self._trail.append(d.site_xpos[self._tip].copy())
        self._sample_time = 0.0
        self._error = None

    def step(self):
        if self._error:
            raise RuntimeError(self._error)
        m, d = self.model, self.data
        for profile in self._profiles.values():
            profile.advance()
        mj.mj_step(m, d)
        # mj_step 将 qpos 积分到 t+h，但几何量仍属于 t；在反馈前同步。
        mj.mj_forward(m, d)
        self._sync_pinions(d)
        for code in (mj.mjtWarning.mjWARN_BADQPOS, mj.mjtWarning.mjWARN_BADQVEL,
                     mj.mjtWarning.mjWARN_BADQACC, mj.mjtWarning.mjWARN_BADCTRL):
            if d.warning[code].number:
                self._error = f"引擎报告 {code.name}，请检查质量、惯量、增益和时间步，重置后重试"
                raise RuntimeError(self._error)
        self._encoders.sample(d)
        for meter in self._drive_meters.values():
            meter.sample()
        if d.time - self._sample_time >= .025:
            self._sample_time = d.time
            point = d.site_xpos[self._tip].copy()
            if np.linalg.norm(point-self._trail[-1]) > .0003:
                self._trail.append(point)

    def _target(self, joint, value):
        if joint not in self._joints:
            raise ValueError(f"机器人没有关节 {joint}")
        j = self._joints[joint]
        if j.actuator is None:
            raise ValueError(f"{joint} 是无独立执行器的只读关节")
        value = transmission.canonical_target(self, joint, float(value))
        if not isfinite(value) or not j.minimum <= value <= j.maximum:
            raise ValueError(f"{joint} 目标 {value} 超出允许范围 [{j.minimum}, {j.maximum}]")
        return j, value

    def set_target(self, joint, value):
        j, value = self._target(joint, value)
        if joint in self._profiles:
            profile = self._profiles[joint]
            # A gamepad release explicitly holds the measured angle. Discard queued
            # motion immediately, without changing physical velocity or position.
            if value == min(j.maximum, max(j.minimum, float(self.data.qpos[j.q]))):
                self.data.ctrl[j.actuator] = value
                profile.reset()
            else:
                profile.memory[0] = value
        else:
            self.data.ctrl[j.actuator] = value

    def _sync_pinions(self, data):
        # Forward evaluation restores the assembly orientation, including after replay seeks.
        for gear in self._pinions.values():
            gear.sync(data)

    def contact_points(self):
        """当前 forward 解的接触点反馈；法向从 a 指向 b，力/接触偶矩都作用在 b 上。"""
        m,d = self.model,self.data
        if not d.ncon:
            return []
        def geom_name(g):
            return m.geom(g).name or (m.body(m.geom_bodyid[g]).name + f"/geom{g}")
        points = []
        jac_a = np.empty((3,m.nv))
        jac_b = np.empty_like(jac_a)
        wrench = np.empty(6)
        for i,c in enumerate(d.contact):
            axes = c.frame.reshape(3,3)
            a,b = int(c.geom1),int(c.geom2)
            mj.mj_jac(m,d,jac_a,None,c.pos,int(m.geom_bodyid[a]))
            mj.mj_jac(m,d,jac_b,None,c.pos,int(m.geom_bodyid[b]))
            # 两个刚体都取相同的全局作用点，包含转动造成的表面速度。
            relative = (jac_b-jac_a) @ d.qvel
            slip = float(np.linalg.norm(axes[1:] @ relative))
            active = c.efc_address >= 0
            row = dict(a=geom_name(a), b=geom_name(b), distance=float(c.dist),
                       point_world_m=c.pos.tolist(),normal_a_to_b=axes[0].tolist(),
                       constraint_active=bool(active),slip_speed_m_s=slip,
                       normal_force_n=None,tangent_force_n=None,
                       force_world_on_b_n=None,torque_world_on_b_nm=None)
            if active:
                mj.mj_contactForce(m,d,i,wrench)
                row.update(normal_force_n=float(wrench[0]),tangent_force_n=float(np.linalg.norm(wrench[1:3])),
                           force_world_on_b_n=(axes.T @ wrench[:3]).tolist(),
                           torque_world_on_b_nm=(axes.T @ wrench[3:]).tolist())
            points.append(row)
        return points

    def state(self):
        m, d = self.model, self.data
        quat = np.empty(4)
        mj.mju_mat2Quat(quat, d.site_xmat[self._tip])
        joints = {}
        for name,j in self._joints.items():
            velocity = float(d.qvel[m.jnt_dofadr[j.index]])
            meter = self._drive_meters.get(name)
            joints[name] = dict(value=float(d.qpos[j.q]), velocity=velocity,
                                target=float(d.ctrl[j.actuator]) if meter is not None else None,
                                minimum=j.minimum, maximum=j.maximum, kind=j.kind,
                                drive=meter.state(velocity) if meter is not None else None)
            if name in self._pinions:
                drive = joints[name]["drive"]
                drive["pinion_delta"] = self._pinions[name].phase(d)
                if name in self._profiles:
                    profile = self._profiles[name]
                    joints[name]["target"] = float(profile.memory[0])
                    drive.update(profile.state())
                value = joints[name]["value"]
                drive["tracking_error_rad"] = joints[name]["target"] - value
                drive["limit_excess_rad"] = value - min(j.maximum, max(j.minimum, value))
        contacts = self.contact_points()
        return dict(time=float(d.time), joints=joints, tip=dict(pos=d.site_xpos[self._tip].tolist(),
                    quat=quat.tolist()), objects={k: d.xpos[b].tolist() for k, b in self._objects.items()},
                    contacts=contacts, error=self._error)

    def frames(self, names=None):
        return take_snapshot(self._frame_bindings, self.data, names)

    def _add_followers(self, values):
        reference = self.model.qpos0
        for follower, (master, poly) in self._coupling.items():
            if master in values and follower not in values:
                x = values[master] - reference[self._joints[master].q]
                values[follower] = reference[self._joints[follower].q] + np.polynomial.polynomial.polyval(x, poly)

    def forward(self, values=None):
        """按父链坐标、关节轴和零位独立计算位姿，缺省关节取实际反馈。"""
        m, d = self.model, self.data
        values = values or {}
        unknown = set(values) - self._joints.keys()
        if unknown:
            raise ValueError(f"未知关节 {unknown}")
        values = {k: float(v) for k, v in values.items()}
        if not all(isfinite(v) for v in values.values()):
            raise ValueError("运动学输入必须为有限数")
        self._add_followers(values)
        # 只读求值；不调用 mj_forward，不写实时的 qpos。
        p, R = np.zeros(3), np.eye(3)
        def rotation(quat):
            mat = np.empty(9)
            mj.mju_quat2Mat(mat, quat)
            return mat.reshape(3, 3)
        for b in self._bodies:
            p = p + R @ m.body_pos[b]
            R = R @ rotation(m.body_quat[b])
            for j in range(m.body_jntadr[b], m.body_jntadr[b] + m.body_jntnum[b]):
                item = self._joints[m.joint(j).name]
                delta = float(values.get(m.joint(j).name, d.qpos[item.q])) - m.qpos0[item.q]
                if item.kind == "slide":
                    p += R @ (m.jnt_axis[j] * delta)
                else:
                    quat = np.empty(4)
                    mj.mju_axisAngle2Quat(quat, m.jnt_axis[j], delta)
                    moved = R @ rotation(quat)
                    p += (R - moved) @ m.jnt_pos[j]
                    R = moved
        p += R @ m.site_pos[self._tip]
        quat = np.empty(4)
        mj.mju_mat2Quat(quat, (R @ rotation(m.site_quat[self._tip])).ravel())
        return {"pos": p.tolist(), "quat": quat.tolist()}

    def sensors(self):
        return self._encoders.snapshot()

    def cameras(self):
        return deepcopy(self._cameras)

    def _require_camera_rendering(self):
        if not self.render_enabled:
            raise RuntimeError("本次使用无渲染模式，不能生成相机图像")

    def capture(self, name, depth=False):
        """在当前仿真时刻获取具名相机 BGR 图像、可选米制 Z 深度及标定信息。"""
        if name not in self._cameras:
            raise ValueError(f"没有名为 {name} 的相机，可用相机：{', '.join(self._cameras)}")
        self._require_camera_rendering()
        return self._capture_camera(name,depth,self.data)

    def capture_set(self, names=None, depth=False):
        """Copy the integrated native state once before rendering any selected camera."""
        if names is None:
            names = list(self._cameras)
        if not isinstance(names,(list,tuple)) or not names or not all(isinstance(n,str) for n in names):
            raise ValueError("请选择至少一个相机，按名称列表或元组传入。")
        if len(set(names))!=len(names):
            raise ValueError("同组采集的相机名称重复。")
        unknown = [n for n in names if n not in self._cameras]
        if unknown:
            raise ValueError("未配置相机 "+", ".join(unknown))
        if type(depth) is not bool:
            raise ValueError("depth 须为 True 或 False")
        self._require_camera_rendering()
        if self._camera_snapshot is None:
            self._camera_snapshot = mj.MjData(self.model)
        mj.mj_copyData(self._camera_snapshot,self.model,self.data)
        return {n:self._capture_camera(n,depth,self._camera_snapshot) for n in names}

    def _capture_camera(self, name, depth, data):
        self._sync_pinions(data)
        c = self._cameras[name]
        size = (c["height"], c["width"])
        renderer = self._camera_renderers.pop(size,None)
        if renderer is None:
            # A fixed and a mounted camera often have different resolutions. Reuse their two contexts.
            if len(self._camera_renderers)>=2:
                self._camera_renderers.pop(next(iter(self._camera_renderers))).close()
            renderer = mj.Renderer(self.model, *size)
        self._camera_renderers[size] = renderer
        opt = mj.MjvOption()
        opt.geomgroup[:] = [1,1,1,0,0,0]
        opt.sitegroup[:] = 0
        renderer.update_scene(data, camera=name, scene_option=opt)
        frame = camera_metadata(c, self.model, data)
        frame.update(mount=c["mount"],width=c["width"],height=c["height"],depth_unit="m" if depth else None,
                     camera_axes="OpenCV: +X right, +Y down, +Z forward")
        frame["bgr"] = np.ascontiguousarray(renderer.render()[:,:,::-1])
        frame["depth"] = None
        if depth:
            try:
                renderer.enable_depth_rendering()
                z = np.ascontiguousarray(renderer.render())
            finally:
                renderer.disable_depth_rendering()
            far = self.model.vis.map.zfar * self.model.stat.extent
            z[z >= far * .999] = np.nan
            frame["depth"] = z
        return frame

    def framing(self):
        """当前可操作对象与机械臂的世界包围盒中心及全尺寸（米）。"""
        m, d = self.model, self.data
        skip = {self._objects[o["name"]] for o in self.project.data["scene"]
                if o["kind"] in ("target", "table")}
        indices = [i for i in range(m.ngeom) if i == self._workplane or m.geom_bodyid[i] not in skip]
        if not indices:
            return list(self.project.data["base"]["pos"]), [.1, .1, .1]
        rot = d.geom_xmat[indices].reshape(-1, 3, 3)
        local = m.geom_aabb[indices]
        centers = d.geom_xpos[indices] + np.einsum("nij,nj->ni", rot, local[:, :3])
        halfsize = np.einsum("nij,nj->ni", abs(rot), local[:, 3:])
        lower = (centers - halfsize).min(axis=0)
        upper = (centers + halfsize).max(axis=0)
        return ((lower + upper)*.5).tolist(), (upper - lower).tolist()

    def _draw_workplane(self, line):
        """绘制随桌面移动的辅助线，不向物理模型、相机或点选结果添加物体。"""
        idx = self._workplane
        x, y, z = self.model.geom_size[idx]
        rotate = self.data.geom_xmat[idx].reshape(3, 3)
        center = self.data.geom_xpos[idx] + rotate[:, 2] * (z + .0001)
        # 每小格 50 mm。放大桌面后限制网格密度，以免挤占场景几何配额。
        spacing = .05 * max(1, np.ceil(max(x, y) / 2.5))
        for axis, (width, height) in enumerate(((x, y), (y, x))):
            stride = rotate[:, axis] * spacing
            span = rotate[:, 1 - axis] * height
            count = int(width / spacing + 1e-8)
            for i in range(-count, count + 1):
                p = center + i * stride
                shade = (.38, .43, .48, 1.) if i % 2 == 0 else (.48, .53, .57, 1.)
                line(p - span, p + span, shade, 1.)

    def _draw_dead_zone(self, scene, line):
        """只在轨道视口的末端平面标记禁入圆，不改变物理几何与相机图像。"""
        zone = self.dead_zone
        if zone is None or zone.radius <= 0 or scene.ngeom >= scene.maxgeom:
            return
        center = np.array((*zone.center, self.data.site_xpos[self._tip, 2]))
        disc = scene.geoms[scene.ngeom]
        mj.mjv_initGeom(disc, mj.mjtGeom.mjGEOM_CYLINDER,
                        np.array([zone.radius, .00005, 0.]), center, np.eye(3).ravel(),
                        np.array([1., .20, .045, .27], np.float32))
        disc.category = mj.mjtCatBit.mjCAT_DECOR
        disc.castshadow = 0
        disc.emission, disc.specular = .38, 0.
        scene.ngeom += 1
        count = min(96, scene.maxgeom - scene.ngeom)
        if count >= 12:
            theta = np.arange(count) * (2 * np.pi / count)
            ring = center + zone.radius * np.column_stack((np.cos(theta), np.sin(theta), np.zeros(count)))
            for i, point in enumerate(ring):
                line(ring[i-1], point, (1., .26, .06, 1.), 2.5)

    def render(self, width, height, azimuth, elevation, distance, lookat,
               collision=False, axes=True, trail=True):
        if not self.render_enabled:
            raise RuntimeError("本次使用无渲染模式，不能绘制三维视口")
        width, height = int(width), int(height)
        if not (1 <= width <= 1024 and 1 <= height <= 1024):
            raise ValueError("视口尺寸超出 1 至 1024 像素范围")
        if self._size != (width, height):
            if self._renderer is not None and not resize_region(self._renderer, width, height):
                self._renderer.close()
                self._renderer = self._size = None
            if self._renderer is None:
                self._renderer = mj.Renderer(self.model, height, width)
            self._size = (width, height)
        cam, opt = mj.MjvCamera(), mj.MjvOption()
        cam.azimuth, cam.elevation, cam.distance = azimuth, elevation, distance
        cam.lookat[:] = lookat
        opt.geomgroup[:] = [1, 1, not collision, collision, 0, 0]
        opt.sitegroup[:] = 0
        self._sync_pinions(self.data)
        self._renderer.update_scene(self.data, camera=cam, scene_option=opt)
        scene = self._renderer.scene
        if collision:
            touching = {index for c in self.data.contact for index in (c.geom1, c.geom2)}
            for geom in scene.geoms[:scene.ngeom]:
                if geom.objtype == mj.mjtObj.mjOBJ_GEOM:
                    # A resting block often touches the table throughout an entire run.
                    # Keep the desk neutral so contact on one object cannot tint the floor.
                    kind = self._scene_geoms.get(geom.objid)
                    geom.matid = -1
                    if kind == "table":
                        geom.rgba[:] = (.35, .37, .40, 1)
                    elif geom.objid in touching:
                        geom.rgba[:] = (.96, .44, .12, 1)
                    elif kind is not None:
                        geom.rgba[:] = (.54, .57, .61, 1)
                    else:
                        geom.rgba[:] = (.08, .29, .62, 1)
        length = min(.09, max(.025, .1*self.model.stat.extent))
        def line(start, end, color, radius, arrow=False):
            if scene.ngeom >= scene.maxgeom:
                return
            geom = scene.geoms[scene.ngeom]
            typ = mj.mjtGeom.mjGEOM_ARROW if arrow else mj.mjtGeom.mjGEOM_LINE
            mj.mjv_initGeom(geom, typ, np.zeros(3), np.zeros(3), np.eye(3).ravel(), np.array(color, np.float32))
            mj.mjv_connector(geom, typ, radius, np.asarray(start), np.asarray(end))
            scene.ngeom += 1
        if self._workplane is not None and not collision:
            self._draw_workplane(line)
        if collision:
            # A target has no contact surface. Only outline its top face in this view.
            for index, kind in self._scene_geoms.items():
                if kind != "target":
                    continue
                x, y, z = self.model.geom_size[index]
                top = np.array([[-x,-y,z], [x,-y,z], [x,y,z], [-x,y,z]])
                points = top @ self.data.geom_xmat[index].reshape(3, 3).T + self.data.geom_xpos[index]
                for i in range(4):
                    line(points[i-1], points[i], (.98, .98, 1., 1.), 2.)
        if axes:
            colors = [(1,.32,.25,1), (.26,.9,.48,1), (.32,.65,1,1)]
            for direction, color in zip(np.eye(3), colors):
                line(np.zeros(3), direction*length, color, length*.034, True)
            p = self.data.site_xpos[self._tip]
            for direction, color in zip(self.data.site_xmat[self._tip].reshape(3,3).T, colors):
                line(p, p+direction*length*.56, color, length*.018, True)
            for joint in self._joints.values():
                anchor, axis = self.data.xanchor[joint.index], self.data.xaxis[joint.index]
                line(anchor, anchor + axis*length*.77, (1,.72,.22,1), length*.024, True)
        if trail:
            points = list(self._trail)
            for start, end in zip(points, points[1:]):
                line(start, end, (.14,.91,1,1), 2)
        for rect in self.viewport_rects.values():
            rect.draw(scene)
        self._draw_dead_zone(scene, line)
        viewport_overlay = getattr(self, 'viewport_overlay', None)
        if viewport_overlay is not None:
            viewport_overlay(scene, opt)
        return self._renderer.render()

    def pick_frame(self, previous, collision):
        """A reusable snapshot of the orbit viewport, independent of sensor cameras."""
        from .surface_pick import PickFrame
        frame = previous if previous is not None and previous.model is self.model else PickFrame(self.model)
        width, height = self._size
        frame.capture(self, width/height, collision)
        return frame

    def close(self):
        if self._renderer is not None:
            self._renderer.close()
            self._renderer = self._size = None
        for renderer in self._camera_renderers.values():
            renderer.close()
        self._camera_renderers.clear()
        self._camera_snapshot = None
