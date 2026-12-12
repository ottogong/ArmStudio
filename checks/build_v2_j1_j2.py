"""Build the two-axis RevC bench configuration from the local released CAD and mass audit.

Run with ArmStudio/.venv/Scripts/python.exe. Lengths in the source files are mm.
The generated robot directory is self-contained. The original CAD is read-only.
"""
import argparse
import csv
from hashlib import sha256
import io
import json
from pathlib import Path
import xml.etree.ElementTree as ET
from zipfile import ZipFile

import numpy as np


APP = Path(__file__).resolve().parents[1]
GROUPS = {"B": "base", "L1": "upper", "L2": "forearm"}
REFERENCE = {"B": 0., "L1": 30., "L2": 125.}
J1 = np.array([0., -150., 152.])
J2 = np.array([300 * np.cos(np.deg2rad(30)), 0., 151.])
ORIGIN = {"B": np.array([0., -150., 0.]), "L1": J1, "L2": J2}
OMIT = {
    "B_A01_base", "J1_A05_sensor_slide", "J1_pcb_M3x12_1", "J1_pcb_M3x12_2",
    "L2_A10_forearm_outer", "L2_rail_M3x35_3", "L2_rail_M3x35_4",
    "L2_rail_nut_3", "L2_rail_nut_4",
}
ORIGINAL = "3758c816d0da836cc21996b21292ba0c037d28c7af906903519cc32104db4564"
CACHE = "6f6c4bee8958821f3478b30697dab70b9efe67042a66d4d6936a626847eda9d0"
REVC = "906f04caddca1d1ba44d0e9bef3b37ca2f40e167dce9e66af20c0c9032628c89"
SPACER = "12d04077a8b89a1b10bff84f62c5f2451f2a5faae0230b2c0ece2bec66a7409d"
STL = np.dtype([("normal", "<f4", 3), ("triangle", "<f4", (3, 3)), ("attr", "<u2")])


def vec(values):
    return " ".join(f"{x:.12g}" for x in values)


def rotation(degrees):
    c, s = np.cos(np.deg2rad(degrees)), np.sin(np.deg2rad(degrees))
    return np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]])


def verified(path, expected):
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != expected:
        raise ValueError(f"来源文件已变更，请重新核对装配版本：{path}")
    return raw


def read_stl(raw):
    count = int.from_bytes(raw[80:84], "little")
    if len(raw) != 84 + 50 * count:
        raise ValueError("STL 三角形数量不符")
    return np.frombuffer(raw, dtype=STL, offset=84)["triangle"].astype(float)


def write_mesh(path, tri):
    records = np.zeros(len(tri), dtype=STL)
    records["triangle"] = tri
    normal = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    records["normal"] = normal / np.maximum(1e-12, np.linalg.norm(normal, axis=1))[:, None]
    path.write_bytes(bytes(80) + len(tri).to_bytes(4, "little") + records.tobytes())


def moving_inertia(rows, solids, group):
    """CAD central shape tensors scaled to estimated masses; ledger COM + parallel axes."""
    points = np.array([[float(row[k]) for k in ("X", "Y", "Z")] for row in rows])
    points[:, 2] -= ORIGIN[group][2]
    points *= .001
    masses = np.array([float(row["m"]) * .001 for row in rows])
    center = np.average(points, axis=0, weights=masses)
    tensor = np.zeros((3, 3))
    R = rotation(REFERENCE[group])
    for row, mass, delta in zip(rows, masses, points-center):
        if row["name"] in solids:
            solid = solids[row["name"]]
            shape = np.array(solid["inertia"]) / solid["v"]  # mm², world axes about CAD COM
            np.testing.assert_allclose(shape[2, 2], float(row["k2"]), atol=.001)
            tensor += mass * 1e-6 * (R.T @ shape @ R)
        elif not row["name"].startswith("附加_线束扎带_"):
            raise ValueError(f"无 CAD 惯量：{row['name']}")
        tensor += mass * (np.dot(delta, delta) * np.eye(3) - np.outer(delta, delta))
    eigen = np.linalg.eigvalsh(tensor)
    if not (eigen[0] > 0 and eigen[2] < eigen[0] + eigen[1]):
        raise ValueError(f"{group} 惯量不满足主惯量约束")
    return float(masses.sum()), center, tensor


def color(name):
    if any(word in name for word in ("A02_", "A03_")):
        return ".78 .49 .18 1"
    if "17HS" in name:
        return ".23 .27 .31 1"
    if "PCB" in name or "chip" in name:
        return ".17 .45 .31 1"
    if "LCF6" in name:
        return ".64 .69 .72 1"
    if any(word in name for word in ("_A0", "spacer")):
        return ".20 .53 .54 1"
    return ".57 .60 .64 1"


def add_mesh(assets, body, folder, name, tri):
    write_mesh(folder / (name + ".stl"), tri)
    ET.SubElement(assets, "mesh", name=name, file=f"meshes/{name}.stl", scale=".001 .001 .001")
    ET.SubElement(body, "geom", name=f"{name}_visual", mesh=name, type="mesh", group="2",
                  contype="0", conaffinity="0", mass="0", rgba=color(name))


def proxies(bodies):
    # Mean swept outer shapes of the mounted parts. Positive clearances and the actual rail end
    # matter here. Cosmetic teeth, T-slots, bores and clamp hardware are not contact surfaces.
    boxes = {
        "B": [("base_foot", [0, -13.5, 6.5], [100, 115, 13]),
              ("base_back", [-24, -41, 80], [9, 50, 134]),
              ("shoulder_motor", [0, -45, 124], [42.3, 42.3, 42])],
        "L1": [("shoulder_socket", [42.75, 0, 32], [130.5, 45, 28]),
               ("upper_rail", [130, 0, 34], [200, 20, 20]),
               ("elbow_socket", [244, 0, 24], [160, 55, 48])],
        "L2": [("forearm_socket", [39, 0, -31], [120, 40, 24]),
               ("forearm_rail", [150, 0, -31], [200, 20, 20])],
    }
    for group, components in boxes.items():
        for name, center, extent in components:
            ET.SubElement(bodies[group], "geom", name=name, type="box", group="3",
                          pos=vec(np.array(center)*.001), size=vec(np.array(extent)*.0005))
    ET.SubElement(bodies["B"], "geom", name="bearing_housing", type="cylinder", group="3",
                  pos="0 0 .130", size=".023 .021")


def bearing_clamp(body):
    """Nominal M3x16 pan screw and nut from RevC fit/check_fasteners.py; visual envelopes."""
    # Local +X after the installation's +90° about Z is world +Y.
    # The screw runs along native -Y, i.e. world +X; its head underside is x=-6.4 mm.
    for name, x1, x2, radius in (("clamp_shank", -6.4, 9.6, 1.5),
                                  ("clamp_head", -9., -6.4, 3.),
                                  ("clamp_nut_envelope", 6.4, 8.8, 3.175)):
        line = np.array([x1, 27.4, 146.4, x2, 27.4, 146.4]) * .001
        ET.SubElement(body, "geom", name=name, type="cylinder", fromto=vec(line),
                      size=f"{radius*.001:g}", group="2", contype="0", conaffinity="0",
                      mass="0", rgba=".58 .61 .64 1")


def build(source, dest):
    cad = source / "cad"
    rev = cad / "J1_A01_integral_revC"
    verified(cad / "Arm500_assembly.step", ORIGINAL)
    cache = source / "_work" / f"display_{ORIGINAL[:12]}.npz"
    verified(cache, CACHE)
    revised = read_stl(verified(rev/"A01_base_RevC.stl", REVC))
    spacer = read_stl(verified(rev/"A01_outer_ring_spacer_21.stl", SPACER))
    audit_file = source / "output/Arm500_R2_结构审查复算附件.zip"
    with ZipFile(audit_file) as archive:
        assert ORIGINAL in archive.read("data/input_sha256.txt").decode()
        solids = json.loads(archive.read("data/step_instances.json"))
        ledger = archive.read("data/component_ledger.csv").decode("utf-8-sig")
        rows = [r for r in csv.DictReader(io.StringIO(ledger)) if r["group"] in GROUPS
                and r["name"] not in OMIT and not r["name"].startswith(("B_platen_", "B_nut_", "B_washer_"))]
    meshes = dest/"meshes"
    meshes.mkdir(exist_ok=True, parents=True)
    root = ET.Element("mujoco", model="V2_J1_J2")
    ET.SubElement(root, "compiler", angle="radian")
    assets = ET.SubElement(root, "asset")
    world = ET.SubElement(root, "worldbody")
    base = ET.SubElement(world, "body", name="base")
    upper = ET.SubElement(base, "body", name="upper", pos="0 0 .152", euler=vec([0, 0, np.deg2rad(30)]))
    forearm = ET.SubElement(upper, "body", name="forearm", pos=".3 0 -.001", euler=vec([0, 0, np.deg2rad(95)]))
    bodies = {"B": base, "L1": upper, "L2": forearm}
    actuator = ET.SubElement(root, "actuator")
    audit = {"assembly_sha256": ORIGINAL, "display_cache_sha256": CACHE, "RevC_print_STL_sha256": REVC,
             "spacer_print_STL_sha256": SPACER, "components": {}, "moving_bodies": {}}
    for group, name, ref, limits, kp, force, damping in (
            ("L1", "J1", 30, [-52, 118], 45, 4, 1.9),
            ("L2", "J2", 95, [19, 160], 28, 3, .9)):
        b = bodies[group]
        r = vec(np.deg2rad(limits))
        ET.SubElement(b, "joint", name=name, type="hinge", axis="0 0 1", range=r,
                      ref=f"{np.deg2rad(ref):.12g}", damping=str(damping), armature=".001")
        ET.SubElement(actuator, "position", name=f"{name}_drive", joint=name, kp=str(kp),
                      ctrlrange=r, forcerange=vec([-force, force]))
        mass, center, tensor = moving_inertia([row for row in rows if row["group"] == group], solids, group)
        six = tensor[[0, 1, 2, 0, 0, 1], [0, 1, 2, 1, 2, 2]]
        ET.SubElement(b, "inertial", pos=vec(center), mass=f"{mass:.12g}", fullinertia=vec(six))
        audit["moving_bodies"][GROUPS[group]] = dict(mass_kg=mass, com_m=center.tolist(),
                                                      inertia_kg_m2=tensor.tolist())
    with np.load(cache) as display:
        for row in rows:
            name, group = row["name"], row["group"]
            if name.startswith("附加_线束扎带_"):
                continue
            tri = (display[name] - ORIGIN[group]) @ rotation(REFERENCE[group])
            add_mesh(assets, bodies[group], meshes, name, tri)
            audit["components"][name] = GROUPS[group]
    # Using the supplied print STL: its bottom is at z=0. Table-relative A01 begins on A00
    # at +5 mm. The 21-mm spacer begins at gear-local -29 => table +123 mm.
    for name, tri, height in (("B_A01_RevC", revised, 5.), ("B_outer_ring_spacer_21", spacer, 123.)):
        np.testing.assert_allclose(tri[:, :, 2].min(), 0., atol=.001)
        add_mesh(assets, base, meshes, name, tri @ rotation(90).T + [0, 0, height])
        audit["components"][name] = "base"
    bearing_clamp(base)
    # Blue witness marks are visual aids on the exposed faces of the two 7.2 mm hubs.
    ET.SubElement(assets, "material", name="pinion_index", rgba=".035 .24 .76 1", emission=".6")
    for axis, body, pos in (("J1", base, ".0048 -.045 .1651"),
                            ("J2", upper, ".2598 0 -.0141")):
        ET.SubElement(body, "geom", name=axis + "_pinion_index_visual", type="box",
                      pos=pos, size=".0019 .00085 .0001", group="2", mass="0",
                      contype="0", conaffinity="0", material="pinion_index")
    proxies(bodies)
    ET.SubElement(forearm, "site", name="tip", pos=".25 0 -.031", size=".0025", rgba=".88 .40 .1 1")
    contact = ET.SubElement(root, "contact")
    ET.SubElement(contact, "exclude", body1="base", body2="upper")
    ET.indent(root)
    ET.ElementTree(root).write(dest/"robot.xml", encoding="utf-8", xml_declaration=True)
    (dest/"source.json").write_text(json.dumps(audit, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
    return audit


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=APP.parent/"Arm500_R2")
    parser.add_argument("--out", type=Path, default=APP/"examples/V2_J1_J2/robot")
    args = parser.parse_args()
    info = build(args.source, args.out)
    print(json.dumps(info["moving_bodies"], indent=2))
