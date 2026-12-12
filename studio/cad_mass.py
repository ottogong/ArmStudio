"""Estimate link inertia from central STEP moments and explicit per-occurrence inputs."""
import hashlib
import json
import math
from pathlib import Path
import xml.etree.ElementTree as ET

import numpy as np

from .project import Project, atomic_write, local_file
from .robot import _store, asset_files


CATALOG = "engineering/step-solids.json"
INPUTS = "engineering/mass-inputs.json"


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def pack(data):
    return (json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode()


def model_signature(project):
    xml = local_file(project.root, project.data["robot"])
    root = ET.parse(xml).getroot()
    for body in root.iter("body"):
        for inertial in body.findall("inertial"):
            body.remove(inertial)
    canonical = ET.canonicalize(ET.tostring(root, encoding="unicode"), strip_text=True)
    assets = [(path.relative_to(xml.parent).as_posix(), digest(path.read_bytes()))
              for path in sorted(asset_files(xml))]
    return digest(pack([canonical, assets]))


def load_catalog(project):
    path = local_file(project.root, CATALOG)
    data = json.loads(path.read_text("utf-8-sig"))
    if data["schema"] != "armstudio.step-moments/1" or data["model_signature"] != model_signature(project):
        raise ValueError("模型、分件文件或连杆坐标已变化，请为当前模型重新提取 STEP 清单。")
    ids = [part["id"] for part in data["parts"]]
    if not ids or len(ids) != len(set(ids)):
        raise ValueError("STEP 分件编号缺失或重复。")
    return data


def tensor(six):
    xx, yy, zz, xy, xz, yz = six
    return np.array([[xx, xy, xz], [xy, yy, yz], [xz, yz, zz]], dtype=float)


def six_elements(matrix):
    return matrix[[0, 1, 2, 0, 0, 1], [0, 1, 2, 1, 2, 2]].tolist()


def require_tensor(matrix):
    if not np.isfinite(matrix).all():
        raise ValueError("惯量含非有限值。")
    a, b, c = np.linalg.eigvalsh(matrix)
    if a <= 0 or a+b < c*(1-1e-7):
        raise ValueError("惯量须正定且主惯量满足三角条件。")


def entry(kind, value, note):
    if kind not in ("mass_g", "density_kg_m3", "excluded"):
        raise ValueError("请选择质量、密度或说明排除。")
    if not isinstance(note, str) or not note.strip():
        raise ValueError("请填写来源或假设。")
    if kind == "excluded":
        value = None
    elif not isinstance(value, (float, int)) or isinstance(value, bool) or not math.isfinite(value) or value <= 0:
        raise ValueError("质量或密度须是正的有限数值。")
    return dict(kind=kind, value=value, note=note.strip())


def distribute_group_mass(parts, grams, note):
    """Allocate one weighed total, under an explicit common-density assumption."""
    entry("mass_g", grams, note)
    if len(parts) < 2 or len({p["body"] for p in parts}) != 1:
        raise ValueError("合称分配需要同一刚体上的至少两个分件。")
    if any(p.get("problem") or not math.isfinite(p["volume_m3"]) or p["volume_m3"] <= 0 for p in parts):
        raise ValueError("所选分件需要完整的 STEP 体积。")
    total_volume = sum(p["volume_m3"] for p in parts)
    density = grams*.001/total_volume
    ids = ", ".join(p["id"] for p in parts)
    source = f"{note.strip()}。合计 {grams:g} g，按录入时 {ids} 的 STEP 体积比例分配。"
    return {p["id"]: entry("density_kg_m3", density, source) for p in parts}


def combine(parts, inputs):
    """Report covered mass even if a link is incomplete. Missing solid data never becomes zero."""
    unresolved, excluded, terms = [], [], []
    for p in parts:
        key = p["id"]
        spec = inputs.get(key)
        if spec is None:
            unresolved.append(key)
            continue
        spec = entry(**spec)
        if spec["kind"] == "excluded":
            excluded.append(key)
            continue
        if p.get("problem"):
            unresolved.append(key)
            continue
        volume = p["volume_m3"]
        if not math.isfinite(volume) or volume <= 0:
            raise ValueError(f"{key} 的体积无效。")
        mass = spec["value"] * (0.001 if spec["kind"] == "mass_g" else volume)
        center = np.asarray(p["center_m"], dtype=float)
        if center.shape != (3,) or not np.isfinite(center).all():
            raise ValueError(f"{key} 的局部质心无效。")
        central = tensor(p["unit_inertia_m5"]) * (mass/volume)
        require_tensor(central)
        terms.append((mass, center, central))
    mass = sum(x[0] for x in terms)
    report = dict(total=len(parts), included=len(terms), excluded=excluded, missing=unresolved,
                  complete=bool(terms) and not unresolved, mass_kg=mass)
    if terms:
        center = sum(m*c for m, c, _ in terms)/mass
        inertia = np.zeros((3, 3))
        for m, c, local in terms:
            d = c-center
            inertia += local + m*(np.dot(d, d)*np.eye(3) - np.outer(d, d))
        require_tensor(inertia)
        report.update(center_m=center.tolist(), inertia_kg_m2=six_elements(inertia))
    return report


def results(catalog, inputs):
    parts = catalog["parts"]
    if set(inputs) - {p["id"] for p in parts}:
        raise ValueError("质量表中包含其他清单的分件。")
    return {body: combine([p for p in parts if p["body"] == body], inputs)
            for body in dict.fromkeys(p["body"] for p in parts)}


def save_inputs(path, catalog, inputs):
    results(catalog, inputs)
    atomic_write(path, pack(dict(schema="armstudio.mass-inputs/1", catalog_sha256=digest(pack(catalog)), inputs=inputs)))


def read_inputs(path, catalog):
    data = json.loads(Path(path).read_text("utf-8-sig"))
    if data["schema"] != "armstudio.mass-inputs/1" or data["catalog_sha256"] != digest(pack(catalog)):
        raise ValueError("称重表与当前 STEP 清单不匹配。")
    results(catalog, data["inputs"])
    return data["inputs"]


def save_version(project, catalog, inputs, bodies, folder):
    """Transactionally clone. Replace only the selected complete links' inertial elements."""
    if Project.open(project.root).data != project.data:
        raise ValueError("源工程清单已经变化，请重新打开工程后再输出个人副本。")
    bodies = tuple(dict.fromkeys(bodies))
    if not bodies:
        raise ValueError("请选至少一个完整连杆。")
    reports = results(catalog, inputs)
    if any(body not in reports or not reports[body]["complete"] for body in bodies):
        raise ValueError("所选连杆仍缺分件几何或质量输入。")
    def prepare(clone):
        if load_catalog(clone) != catalog:
            raise ValueError("工程或 STEP 清单已修改，请重新打开质量估算。")
        root = ET.parse(local_file(clone.root, clone.data["robot"])).getroot()
        def formatted(values):
            return " ".join(format(v, ".16g") for v in values)
        for name in bodies:
            body = next(b for b in root.iter("body") if b.get("name") == name)
            old = body.find("inertial")
            if old is not None:
                body.remove(old)
            report = reports[name]
            body.insert(0, ET.Element("inertial", mass=formatted([report["mass_kg"]]),
                                      pos=formatted(report["center_m"]),
                                      fullinertia=formatted(report["inertia_kg_m2"])))
        _store(clone, root, clone.data["tip"])
        save_inputs(clone.root/INPUTS, catalog, inputs)
        atomic_write(clone.root/"engineering/applied-mass.json", pack({b: reports[b] for b in bodies}))
    return project.save_as(folder, prepare=prepare)
