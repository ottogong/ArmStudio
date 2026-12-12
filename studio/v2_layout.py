"""V2 裸臂的四个实际定位孔。只在临时项目和另存的项目内生成新修订。"""
from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256
from math import degrees, isfinite, radians
from pathlib import Path
from tempfile import TemporaryDirectory
import xml.etree.ElementTree as ET

import numpy as np

from .control import Session
from .project import Project, local_file
from .robot import asset_files, store_xml


HOLES = {290: 59, 300: 49, 310: 39, 320: 29}
MESH_DIGEST = "ec1a168c7dbd323e097f924e9e846797c74a98d2c3b0b7ba422239580ddf98be"
# Reduction of data/component_ledger.csv at nominal L1=300 mm. Only the 21 moving
# components on upper translate. The 25 g harness remains at the nominal ledger COM.
SHIFTED_KG = .5201488220527972
FIRST_KG_M = np.array([.12289159114512538, 3.5208266797985345e-06, .014113118078579158])
UPPER_KG = .6834478873835287
COM = np.array([.1919980546598828, .00001030314522122545, .025997576037])
I_COM = np.array([[.00024752139977, 5.8526276073e-8, -.0000865480995776],
                  [5.8526276073e-8, .00683939420716, -1.23394324355e-7],
                  [-.0000865480995776, -1.23394324355e-7, .00678731934033]])


@dataclass(frozen=True)
class Layout:
    arm_mm: int
    base_mm: tuple

    def __post_init__(self):
        if type(self.arm_mm) is not int or self.arm_mm not in HOLES:
            raise ValueError("请选择 V2 实际的 290、300、310 或 320 mm 孔距")
        if len(self.base_mm) != 3 or not all(isfinite(a) and abs(a) <= 10000 for a in self.base_mm):
            raise ValueError("试排底座需要三个有限的毫米坐标，范围 ±10 m")

    @property
    def dx(self):
        return (self.arm_mm - 300) / 1000

    def inertia(self):
        # Translate the subset's second moments, then shift the full tensor
        # from the old combined center to the new one (SI throughout).
        d = np.array([self.dx, 0., 0.])
        center = COM + SHIFTED_KG / UPPER_KG * d
        delta = (np.outer(FIRST_KG_M, d) + np.outer(d, FIRST_KG_M) + SHIFTED_KG * np.outer(d, d)
                 - UPPER_KG * (np.outer(center, center) - np.outer(COM, COM)))
        return center, I_COM + np.eye(3) * np.trace(delta) - delta


def _vec(v):
    return " ".join(f"{x:.14g}" for x in v)


def _six(I):
    return I[[0, 1, 2, 0, 0, 1], [0, 1, 2, 1, 2, 2]]


def _read(node, key):
    return np.array(list(map(float, node.get(key, "0 0 0").split())))


def _check(node, field, expected):
    value = _read(node, field)
    if value.shape != np.shape(expected) or not np.allclose(value, expected, rtol=1e-8, atol=1e-10):
        raise ValueError(f"工程的 {node.get('name', node.tag)} {field} 已修改，请用原装 V2 或试排副本比较")


def _editable(root):
    if root.get("model") != "V2_J1_J2":
        raise ValueError("请打开 V2 双轴裸臂或其试排副本")
    upper = root.find("./worldbody/body[@name='base']/body[@name='upper']")
    if upper is None or upper.find("body[@name='forearm']") is None or upper.find("inertial") is None:
        raise ValueError("V2 连杆层级或惯量已修改，无法自动试排")
    forearm = upper.find("body[@name='forearm']")
    return upper, forearm, upper.find("inertial")


def _sliding_parts(upper):
    """Names and zero-offset positions in the upper body's own coordinates."""
    parts = []
    for geom in upper.findall("geom[@mesh]"):
        if geom.get("mesh").startswith(("J2_", "L1_LCF6_", "L1_rail_", "L1_A08_")):
            parts.append((geom, (0., 0., 0.)))
        else:
            _check(geom, "pos", [0., 0., 0.])
    if len(parts) != 21:
        raise ValueError("肘部、上臂型材或横栓分件不完整")
    for name, xyz in (("elbow_socket", (.244, 0., .024)), ("upper_rail", (.13, 0., .034)),
                      ("J2_pinion_index_visual", (.2598, 0., -.0141))):
        node = upper.find(f"geom[@name='{name}']")
        if node is not None:
            parts.append((node, xyz))
        elif name != "J2_pinion_index_visual":
            raise ValueError(f"缺少碰撞代理 {name}")
    return parts


def inspect_layout(p):
    """Reject nonstandard geometry or inertia before applying the stock ledger."""
    file = local_file(p.root, p.data["robot"])
    root = ET.parse(file).getroot()
    upper, forearm, body_mass = _editable(root)
    digest = sha256()
    paths = asset_files(file)
    assets = {node.get("name"): (node, path) for node, path in
              zip((n for n in root.findall("asset/*") if n.get("file")), paths)
              if node.tag == "mesh"}
    for name in sorted(assets):
        node, path = assets[name]
        _check(node, "scale", [.001] * 3)
        digest.update(name.encode())
        digest.update(sha256(local_file(p.root, path.relative_to(p.root)).read_bytes()).digest())
    mesh_geoms = root.findall(".//geom[@mesh]")
    if digest.hexdigest() != MESH_DIGEST or sorted(g.get("mesh") for g in mesh_geoms) != sorted(assets):
        raise ValueError("V2 分件网格与原装版本不一致，不能套用原定位孔和质量清单")
    if len(_read(forearm, "pos")) != 3 or p.data["tip"] != "tip" or forearm.find("site[@name='tip']") is None:
        raise ValueError("请先恢复小臂端面中心参考点 tip")
    spec = Layout(round(_read(forearm, "pos")[0] * 1000), tuple(a*1000 for a in p.data["base"]["pos"]))
    _check(upper, "pos", [0., 0., .152])
    _check(forearm, "pos", [spec.arm_mm / 1000, 0., -.001])
    for owner, name in ((upper, "J1"), (forearm, "J2")):
        joint = owner.find(f"joint[@name='{name}']")
        if joint is None or joint.get("type", "hinge") != "hinge":
            raise ValueError("仅支持 V2 的两个转动关节")
        _check(joint, "axis", [0., 0., 1.])
        _check(joint, "pos", [0., 0., 0.])
    _check(forearm.find("site[@name='tip']"), "pos", [.25, 0., -.031])
    center, tensor = spec.inertia()
    _check(body_mass, "mass", [UPPER_KG])
    _check(body_mass, "pos", center)
    _check(body_mass, "fullinertia", _six(tensor))
    for node, at in _sliding_parts(upper):
        _check(node, "pos", np.add(at, [spec.dx, 0., 0.]))
    return spec


def _derive(p, spec):
    root = ET.parse(local_file(p.root, p.data["robot"])).getroot()
    upper, forearm, inertial = _editable(root)
    for node, at in _sliding_parts(upper):
        node.set("pos", _vec(np.add(at, [spec.dx, 0., 0.])))
    forearm.set("pos", _vec([spec.arm_mm / 1000, 0., -.001]))
    center, tensor = spec.inertia()
    inertial.set("pos", _vec(center))
    inertial.set("fullinertia", _vec(_six(tensor)))
    store_xml(p, ET.tostring(root, encoding="utf-8", xml_declaration=True), p.data["tip"])
    p.data["base"]["pos"] = [x / 1000 for x in spec.base_mm]
    p.data["v2_layout"] = dict(length_mm=spec.arm_mm, hole_from_rail_start_mm=HOLES[spec.arm_mm],
                                ledger_length_mm=300, fixed_harness_g=25)


def _summary(s, layout):
    engine = s.engine
    center, inertia = layout.inertia()
    result = dict(length_mm=layout.arm_mm, hole_mm=HOLES[layout.arm_mm], base_mm=layout.base_mm,
                  upper_com_mm=(center*1000).tolist(), upper_izz_kg_m2=float(inertia[2, 2]),
                  elbow_mm=(engine.data.xanchor[engine.model.joint("J2").id]*1000).tolist(),
                  endpoint_mm=[x*1000 for x in s.pose()["pos"]])
    s.set_target("J1", radians(55))
    s.wait(.20)
    result.update(probe_s=s.clock, probe_j1_deg=degrees(s.joints()["J1"]["value"]))
    return result


def prepare_pair(project, spec):
    """Build two independent engines off the GUI thread. No graphics contexts here."""
    source = inspect_layout(project)
    first = Session(project)
    second = None
    try:
        with TemporaryDirectory(prefix="V2-L1-") as root:
            candidate = Project(Path(root), deepcopy(project.data))
            # No manifest, runs, firmware or user scripts are needed for preview.
            for name, raw in first.engine._recording_files.items():
                if name.startswith("source/") and name != "source/project.json":
                    path = candidate.root / name.removeprefix("source/")
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(raw)
            _derive(candidate, spec)
            second = Session(candidate)
        reports = (_summary(first, source), _summary(second, spec))
        first.reset()
        second.reset()
        return (first, second), reports
    except BaseException:
        first.close()
        if second is not None:
            second.close()
        raise


def render_pair(sessions, collision):
    boxes = np.array([s.engine.framing() for s in sessions])
    lo = np.min(boxes[:, 0] - boxes[:, 1] / 2, axis=0)
    hi = np.max(boxes[:, 0] + boxes[:, 1] / 2, axis=0)
    look = (lo + hi) / 2
    distance = float(np.linalg.norm(hi - lo) * 1.32)
    return [s.engine.render(560, 330, 90, -65, distance, look,
                            collision=collision, axes=False, trail=False) for s in sessions]


def save_variant(project, spec, folder, *, base_euler_rad=None):
    """Only publish the destination after both the source checks and a full model compile."""
    if base_euler_rad is not None:
        base_euler_rad = tuple(base_euler_rad)
        if len(base_euler_rad) != 3 or not all(isfinite(x) for x in base_euler_rad):
            raise ValueError("底座的 XYZ 欧拉角需要三个有限数值")
    def prepare(clone):
        inspect_layout(clone)
        _derive(clone, spec)
        if base_euler_rad is not None:
            clone.data["base"]["euler"] = list(base_euler_rad)
        clone.data["name"] = Path(folder).name
        inspect_layout(clone)
        with Session(clone):
            pass
    return project.save_as(folder, prepare=prepare)
