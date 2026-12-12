"""对机器人源 XML 作局部碰撞体修订。尺寸为 m，局部 xyz 欧拉角为 rad。"""
import json
from hashlib import sha256
from xml.dom import minidom

import mujoco as mj
import numpy as np

from . import robot
from .project import local_file


MARKER = "armstudio_collider_editor_v1"
DIMENSIONS = {"box": (2, 2, 2), "sphere": (1,), "capsule": (1, 2), "cylinder": (1, 2)}


def children(node, tag):
    return [item for item in node.childNodes if item.nodeType == item.ELEMENT_NODE and item.tagName == tag]


def numbers(values, count):
    values = np.asarray(values, dtype=float)
    if values.shape != (count,) or not np.isfinite(values).all():
        raise ValueError(f"需要 {count} 个有限数值")
    return values


def as_xml(values):
    return " ".join(f"{v:.15g}" for v in values)


def signature(geom):
    # 其他模型工具可重排属性、空白或引号。比较实际属性键值。
    data = json.dumps(sorted(geom.attributes.items()), ensure_ascii=False).encode("utf8")
    return sha256(data).hexdigest()


class CollisionDraft:
    def __init__(self, project):
        self.revision = project.data["robot"]
        self.source = local_file(project.root, self.revision).read_bytes()
        self.document = minidom.parseString(self.source)
        self.root = self.document.documentElement
        self.bodies = {b.getAttribute("name"): b for b in self.root.getElementsByTagName("body")}
        self.reserved = {o["name"] for o in project.data["scene"]}
        self.custom = next(iter(children(self.root, "custom")), None)
        entries = children(self.custom, "text") if self.custom else []
        self.marker = next((t for t in entries if t.getAttribute("name") == MARKER), None)
        self.owned = json.loads(self.marker.getAttribute("data")) if self.marker else {}
        if not isinstance(self.owned, dict) or any(not isinstance(v, dict) or set(v) != {"link","sha256"}
                                                   for v in self.owned.values()):
            raise ValueError("碰撞体编辑器的归属表无效，请检查模型 custom/text")

    def geoms(self, link):
        return children(self.bodies[link], "geom")

    def unique_name(self, link):
        names = self.reserved | {g.getAttribute("name") for g in self.root.getElementsByTagName("geom")}
        base = link + "_collision"
        name, i = base, 2
        while name in names:
            name = f"{base}_{i}"
            i += 1
        return name

    def editable(self, link, name):
        owner = self.owned.get(name)
        if owner and owner["link"] == link:
            geom = next((g for g in self.geoms(link) if g.getAttribute("name")==name), None)
            return geom is not None and signature(geom) == owner["sha256"]
        return False

    def _existing(self, link, name):
        geom = next((g for g in self.geoms(link) if g.getAttribute("name") == name), None)
        if geom is None or not self.editable(link, name):
            raise ValueError("仅可修改在本工具中添加到该连杆的碰撞体")
        return geom

    def _mark(self):
        if self.marker is None:
            if self.custom is None:
                self.custom = self.document.createElement("custom")
                self.root.appendChild(self.custom)
            self.marker = self.document.createElement("text")
            self.marker.setAttribute("name", MARKER)
            self.custom.appendChild(self.marker)
        self.marker.setAttribute("data", json.dumps(self.owned, ensure_ascii=False, sort_keys=True))

    def put(self, link, name, kind, pos, euler, dimensions, *, original=None):
        old = self._existing(link, original) if original is not None else None
        name = name.strip()
        occupied = {g.getAttribute("name") for g in self.root.getElementsByTagName("geom") if g is not old}
        if not name or any(ord(c)<32 for c in name) or name in occupied | self.reserved:
            raise ValueError("碰撞体需要唯一名称，且不能与场景几何重名")
        if kind not in DIMENSIONS:
            raise ValueError("支持的形状为 box、sphere、capsule 或 cylinder")
        dimensions = numbers(dimensions, len(DIMENSIONS[kind]))
        if min(dimensions) <= 0:
            raise ValueError("碰撞体的每个尺寸必须大于零")
        pose = as_xml(numbers(pos, 3)), as_xml(numbers(euler, 3))
        geom = old if old is not None else self.document.createElement("geom")
        if old is None:
            self.bodies[link].appendChild(geom)
            for key, val in dict(group="3", mass="0", contype="1", conaffinity="1", rgba=".22 .8 .62 .7").items():
                geom.setAttribute(key, val)
        else:
            del self.owned[original]
            for alternative in ("quat", "axisangle", "xyaxes", "zaxis", "fromto"):
                if geom.hasAttribute(alternative):
                    geom.removeAttribute(alternative)
        for key, val in dict(name=name, type=kind, size=as_xml(dimensions/DIMENSIONS[kind]), pos=pose[0], euler=pose[1]).items():
            geom.setAttribute(key, val)
        self.owned[name] = dict(link=link, sha256=signature(geom))
        self._mark()

    def remove(self, link, name):
        self.bodies[link].removeChild(self._existing(link, name))
        del self.owned[name]
        self._mark()

    def apply(self, project):
        if project.data["robot"] != self.revision or local_file(project.root, self.revision).read_bytes() != self.source:
            raise ValueError("机器人已更换或源 XML 已修改，请重新打开碰撞体编辑器")
        robot.store_xml(project, self.document.toxml(encoding="utf-8"), project.data["tip"])


def mesh_box(model, link, geom):
    """从编译后的实际网格顶点求连杆局部包围盒，包含源网格缩放和安装姿态。"""
    if model.geom_bodyid[geom] != model.body(link).id or model.geom_type[geom] != mj.mjtGeom.mjGEOM_MESH:
        raise ValueError("请选择该连杆上的外观网格")
    mesh = model.geom_dataid[geom]
    start = model.mesh_vertadr[mesh]
    verts = model.mesh_vert[start:start+model.mesh_vertnum[mesh]]
    rot = np.empty(9)
    mj.mju_quat2Mat(rot, model.geom_quat[geom])
    local = verts @ rot.reshape(3, 3).T + model.geom_pos[geom]
    lo, hi = local.min(axis=0), local.max(axis=0)
    return (lo + hi)/2, hi-lo
