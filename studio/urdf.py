"""将固定基座 URDF 转为工作台使用的具名、可驱动 MJCF。"""
from dataclasses import dataclass, field
from math import isfinite
import os
from pathlib import Path
import xml.etree.ElementTree as ET

import mujoco as mj
import numpy as np


@dataclass
class ImportOptions:
    tip_link: str = ""
    continuous: dict = field(default_factory=dict)
    hinge_kp: float = 18.
    slide_kp: float = 450.


def _number(value, label):
    try:
        n = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{label} 需要填写数值") from None
    if not isfinite(n):
        raise ValueError(f"{label} 需要有限数值")
    return n


def _vec(values):
    return " ".join(f"{v:.16g}" for v in values)


def _named(parent, tag):
    result = {}
    for node in parent.findall(tag):
        name = node.get("name")
        if not name or name in result:
            raise ValueError(f"URDF 中每个 {tag} 都需要唯一名称，发现 {name!r}")
        result[name] = node
    return result


def inspect_source(root):
    if root.tag != "robot":
        raise ValueError("请选择展开后的 URDF <robot> 描述")
    links, joints = _named(root, "link"), _named(root, "joint")
    children = {}
    parents = set()
    for name, joint in joints.items():
        kind = joint.get("type")
        if kind not in ("fixed","revolute","prismatic","continuous"):
            raise ValueError(f"关节 {name} 的 {kind} 类型超出固定基座导入范围")
        parent, child = joint.find("parent"), joint.find("child")
        if parent is None or child is None:
            raise ValueError(f"关节 {name} 缺少父连杆或子连杆")
        p, c = parent.get("link"), child.get("link")
        if p not in links or c not in links or c in children:
            raise ValueError(f"关节 {name} 引用了缺失的连杆或重复的子连杆")
        children[c] = p
        parents.add(p)
    roots = links.keys() - children.keys()
    if len(roots) != 1:
        raise ValueError("URDF 应有一个固定基座和一棵连通的关节树")
    # Also catch a disconnected cycle when a valid root exists elsewhere.
    connected = set(roots)
    for link in links:
        branch = set()
        node = link
        while node not in connected:
            if node in branch:
                raise ValueError(f"URDF 存在闭环，位于连杆 {node}")
            branch.add(node)
            node = children[node]
        connected.update(branch)
    leaves = [name for name in links if name not in parents]
    best = next((name for name in ("tool0","tcp","tool_tip","tip","ee_link","flange") if name in links), leaves[0])
    return dict(links=list(links), tip=best, leaves=leaves,
                continuous=[j for j,n in joints.items() if n.get("type") == "continuous"])


def _mesh_file(reference, folder):
    if reference.startswith("package://"):
        package, slash, relative = reference[10:].partition("/")
        if not package or not slash or not relative or Path(relative).anchor or ".." in Path(relative).parts:
            raise ValueError(f"无效的 ROS 包网格地址 {reference}")
        for ancestor in (folder, *folder.parents):
            manifest = ancestor/"package.xml"
            if manifest.is_file() and ET.parse(manifest).findtext("name", "").strip() == package:
                return (ancestor/relative).resolve()
        for location in os.environ.get("AMENT_PREFIX_PATH", "").split(os.pathsep):
            candidate = Path(location)/"share"/package/relative
            if location and candidate.is_file():
                return candidate.resolve()
        raise ValueError(f"找不到 ROS 包 {package}。请连同 package.xml 和网格打开源包，或将 filename 改为相对 URDF 的路径。")
    if "://" in reference:
        raise ValueError(f"网格地址 {reference} 需要改为本地文件或 package:// 路径")
    return (folder/reference).resolve()


def _prepare_meshes(source, directory):
    paths, names, assets = {}, {}, {}
    for mesh in source.findall(".//geometry/mesh"):
        path = _mesh_file(mesh.get("filename",""), directory)
        if not path.is_file():
            raise FileNotFoundError(f"找不到 URDF 网格 {path}")
        if path.suffix.lower() not in (".stl", ".obj"):
            raise ValueError(f"网格 {path.name} 需要先转换为 STL 或 OBJ")
        scale = tuple(_number(n, f"{path.name} 网格比例") for n in mesh.get("scale","1 1 1").split())
        if len(scale) != 3 or min(scale) <= 0:
            raise ValueError(f"{path.name} 需要三个正的网格比例")
        key = (path, scale)
        if key not in names:
            name = f"urdf_mesh_{len(paths)}{path.suffix.lower()}"
            names[key] = name
            paths[name] = path
            assets[name] = path.read_bytes()
        mesh.set("filename", names[key])
    return paths, assets


def _joint_specs(source, options):
    specs = {}
    for name, joint in _named(source, "joint").items():
        kind = joint.get("type")
        if kind == "fixed":
            continue
        limit = joint.find("limit")
        if limit is None:
            raise ValueError(f"请为 {name} 在 URDF 的 limit 中填写 effort 和 velocity")
        if kind == "continuous":
            if name not in options.continuous:
                raise ValueError(f"连续轴 {name} 需要在导入时指定有限的仿真工作窗")
            lo, hi = options.continuous[name]
            joint.set("type", "revolute")
            limit.set("lower", str(lo))
            limit.set("upper", str(hi))
        lo = _number(limit.get("lower"), name+" lower")
        hi = _number(limit.get("upper"), name+" upper")
        effort = _number(limit.get("effort"), name+" effort")
        speed = _number(limit.get("velocity"), name+" velocity")
        if lo >= hi or effort <= 0 or speed <= 0:
            raise ValueError(f"{name} 需要递增的关节范围及正的额定力矩/力和速度")
        mimic = joint.find("mimic")
        relation = None
        if mimic is not None:
            relation = (mimic.get("joint"), _number(mimic.get("multiplier",1), name+" multiplier"),
                        _number(mimic.get("offset",0), name+" offset"))
            joint.remove(mimic)  # Create one equivalent direct coupling after selecting reference positions.
        specs[name] = dict(lo=lo, hi=hi, effort=effort, speed=speed, relation=relation,
                           kind="slide" if kind=="prismatic" else "hinge")
    for name, spec in specs.items():
        parent, factor, offset = name, 1., 0.
        visited = set()
        while specs[parent]["relation"]:
            if parent in visited:
                raise ValueError(f"联动关节 {name} 存在循环引用")
            visited.add(parent)
            master, mul, bias = specs[parent]["relation"]
            if master not in specs or specs[master]["kind"] != spec["kind"]:
                raise ValueError(f"{parent} 的联动主轴 {master} 缺失或单位不同")
            offset += factor*bias
            parent, factor = master, factor*mul
        master = specs[parent]
        bounds = sorted((factor*master["lo"]+offset, factor*master["hi"]+offset))
        if bounds[0] < spec["lo"]-1e-10 or bounds[1] > spec["hi"]+1e-10:
            raise ValueError(f"{name} 的联动会超出自身限位，请核对主从轴的工作范围")
        spec.update(master=parent, factor=factor, ref=factor*min(max(0.,master["lo"]),master["hi"])+offset)
    return specs


def _rebase(body, joint, home):
    """MJCF body is described at ref, whereas a URDF origin is described at zero."""
    if not home:
        return
    q = np.fromstring(body.get("quat","1 0 0 0"), sep=" ")
    q /= np.linalg.norm(q)
    axis = np.fromstring(joint.get("axis","0 0 1"), sep=" ")
    axis /= np.linalg.norm(axis)
    if joint.get("type","hinge") == "slide":
        rotation = np.empty(9)
        mj.mju_quat2Mat(rotation, q)
        pos = np.fromstring(body.get("pos","0 0 0"), sep=" ")
        body.set("pos", _vec(pos + rotation.reshape(3,3) @ axis * home))
    else:
        spin, out = np.empty(4), np.empty(4)
        mj.mju_axisAngle2Quat(spin, axis, home)
        mj.mju_mulQuat(out, q, spin)
        body.set("quat", _vec(out))
    joint.set("ref", str(home))


def convert(source, path, options=None):
    """Convert an in-memory URDF, preserving original files and keeping assets local."""
    options = options or ImportOptions()
    info = inspect_source(source)
    tip = options.tip_link or info["tip"]
    if tip not in info["links"]:
        raise ValueError(f"末端连杆 {tip} 不在此 URDF 中")
    for gain in (options.hinge_kp, options.slide_kp):
        if not isfinite(gain) or gain <= 0:
            raise ValueError("仿真位置增益需为正的有限数")
    skipped = []
    for child in list(source):
        if child.tag in ("gazebo", "transmission", "ros2_control"):
            skipped.append(child.tag)
            source.remove(child)
        elif child.tag not in ("link","joint","material"):
            raise ValueError(f"请先展开或转换 URDF 的 <{child.tag}> 节点")
    for origin in source.iter("origin"):
        if set(origin.attrib) - {"xyz","rpy"}:
            raise ValueError("此 URDF 导入器使用固定轴 RPY 与 XYZ，请将其他位姿表示换算后重新导入")
    for joint in source.findall("joint"):
        if any(joint.find(tag) is not None for tag in ("safety_controller","calibration")):
            raise ValueError(f"{joint.get('name')} 含软限位或标定配置，需先确认其在仿真中的工作范围")
    if source.findall(".//material/texture"):
        raise ValueError("此导入器支持 URDF 的 RGBA 材质，请把纹理材质转为颜色或在 MJCF 中配置纹理")
    for link in source.findall("link"):
        for kind in ("visual","collision"):
            for i, element in enumerate(link.findall(kind),1):
                element.set("name", f"{link.get('name')}__{kind}_{i}")
    paths, assets = _prepare_meshes(source, Path(path).resolve().parent)
    specs = _joint_specs(source, options)
    extra = ET.SubElement(source, "mujoco")
    ET.SubElement(extra,"compiler",discardvisual="false",fusestatic="false",strippath="false")
    try:
        native = mj.MjSpec.from_string(ET.tostring(source,encoding="unicode"), assets=assets)
        root = ET.fromstring(native.to_xml())
    except (ValueError, RuntimeError) as exc:
        raise ValueError(f"MuJoCo 未能读取 URDF 的几何或惯量：{exc}") from exc
    for mesh in root.findall("asset/mesh"):
        mesh.set("file", str(paths[mesh.attrib["file"]]))
    bodies = {b.get("name"): b for b in root.iter("body")}
    if tip not in bodies:
        raise ValueError(f"转换后的模型缺少所选末端 {tip}")
    ET.SubElement(bodies[tip],"site", name="tip", size=".003")
    actuator = ET.SubElement(root, "actuator")
    loaded = {j.get("name") for b in bodies.values() for j in b.findall("joint")}
    if loaded != specs.keys():
        raise ValueError("转换后活动关节集合发生变化，请检查固定基座与关节树")
    equality = ET.SubElement(root, "equality") if any(v["relation"] for v in specs.values()) else None
    for body in bodies.values():
        geoms = body.findall("geom")
        visible = [g for g in geoms if g.get("contype") == g.get("conaffinity") == "0"]
        for geom in geoms:
            geom.set("group", "2" if geom in visible else "3" if visible else "0")
        for joint in body.findall("joint"):
            name = joint.get("name")
            spec = specs[name]
            joint.set("range", _vec([spec["lo"], spec["hi"]]))
            _rebase(body, joint, spec["ref"])
            if spec["relation"]:
                ET.SubElement(equality, "joint", joint1=name, joint2=spec["master"],
                              polycoef=_vec([0, spec["factor"], 0, 0, 0]))
            else:
                gain = options.hinge_kp if spec["kind"] == "hinge" else options.slide_kp
                ET.SubElement(actuator, "position", name=f"{name}_drive", joint=name,
                              kp=str(gain), dampratio="1", ctrlrange=_vec([spec["lo"],spec["hi"]]),
                              forcerange=_vec([-spec["effort"],spec["effort"]]), user=str(spec["speed"]))
    from .motion_timing import URDF_SPEEDS
    import json
    custom=ET.SubElement(root,"custom")
    speeds={n:s["speed"] for n,s in specs.items() if not s["relation"]}
    ET.SubElement(custom,"text",name=URDF_SPEEDS,data=json.dumps(speeds,sort_keys=True))
    notes = ["URDF 的位置伺服增益为仿真设定。额定力矩/力用于驱动限幅，路点限速可读取模型声明的关节速度。"]
    if skipped:
        notes.append("源文件另有 " + "、".join(sorted(set(skipped))) + " 配置，未载入这些外部控制器。")
    return root, notes
