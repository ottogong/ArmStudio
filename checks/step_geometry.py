"""Exercise STEP worker as separate processes with native XDE assemblies and original B125 data."""
import argparse
from hashlib import file_digest
from itertools import product
import json
from math import pi
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def digest(path):
    with path.open("rb") as f:
        return file_digest(f, "sha256").hexdigest()


def fixture(output):
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax1, gp_Dir, gp_Pnt, gp_Trsf, gp_Vec
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.Quantity import Quantity_Color, Quantity_TOC_sRGB
    from OCP.STEPCAFControl import STEPCAFControl_Writer
    from OCP.TCollection import TCollection_ExtendedString
    from OCP.TDataStd import TDataStd_Name
    from OCP.TDocStd import TDocStd_Document
    from OCP.TopLoc import TopLoc_Location
    from OCP.XCAFDoc import XCAFDoc_DocumentTool, XCAFDoc_ColorSurf

    doc = TDocStd_Document(TCollection_ExtendedString("XCAF"))
    shapes = XCAFDoc_DocumentTool.ShapeTool_s(doc.Main())
    colors = XCAFDoc_DocumentTool.ColorTool_s(doc.Main())
    def named(label, value):
        TDataStd_Name.Set_s(label, TCollection_ExtendedString(value))
        return label
    def occurrence(parent, definition, name, offset, axis=(0, 0, 1), angle=0):
        tr = gp_Trsf()
        tr.SetRotation(gp_Ax1(gp_Pnt(0, 0, 0), gp_Dir(*axis)), angle)
        tr.SetTranslationPart(gp_Vec(*offset))
        return named(shapes.AddComponent(parent, definition, TopLoc_Location(tr)), name)
    block = named(shapes.AddShape(BRepPrimAPI_MakeBox(12, 7, 5).Shape(), False), "Gauge 12x7x5")
    colors.SetColor(block, Quantity_Color(.8, .2, .1, Quantity_TOC_sRGB), XCAFDoc_ColorSurf)
    pin = named(shapes.AddShape(BRepPrimAPI_MakeCylinder(2, 13).Shape(), False), "Pin D4x13")
    colors.SetColor(pin, Quantity_Color(.1, .5, .9, Quantity_TOC_sRGB), XCAFDoc_ColorSurf)
    edge = named(shapes.AddShape(BRepBuilderAPI_MakeEdge(gp_Pnt(0, 0, 0), gp_Pnt(0, 20, 0)).Shape(), False), "Guide line")
    carrier = named(shapes.NewShape(), "Carrier")
    occurrence(carrier, block, "Block", (3, -2, 6), (1, 0, 0), pi/2)
    occurrence(carrier, pin, "Pin", (20, 0, 3))
    top = named(shapes.NewShape(), "Paired carriers")
    occurrence(top, carrier, "Mount A", (30, 10, -4), (0, 0, 1), pi/2)
    occurrence(top, carrier, "Mount B", (-15, 28, 7), (0, 1, 0), -pi/2)
    occurrence(top, edge, "Datum", (4, 8, 2))
    shapes.UpdateAssemblies()
    writer = STEPCAFControl_Writer()
    assert writer.Transfer(doc) and writer.Write(str(output)) == IFSelect_RetDone


def inch_box(output):
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.Interface import Interface_Static
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
    writer = STEPControl_Writer()
    old = Interface_Static.CVal_s("write.step.unit")
    try:
        assert Interface_Static.SetCVal_s("write.step.unit", "INCH")
        assert writer.Transfer(BRepPrimAPI_MakeBox(12, 7, 5).Shape(), STEPControl_AsIs) == IFSelect_RetDone
        assert writer.Write(str(output)) == IFSelect_RetDone
    finally:
        Interface_Static.SetCVal_s("write.step.unit", old)


def run(action, source, folder, request=None, *, expect=True):
    result = folder/(uuid4().hex+".json")
    cmd = [sys.executable, "-m", "studio.step_worker", action, str(source), str(result)]
    out = folder/("网格 "+uuid4().hex)
    if request is not None:
        req = folder/(uuid4().hex+".json")
        req.write_text(json.dumps(request, ensure_ascii=False), encoding="utf-8")
        cmd.extend(["--request", str(req), "--out", str(out)])
    proc = subprocess.run(cmd, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=90)
    payload = json.loads(result.read_text(encoding="utf-8"))
    assert payload["ok"] is expect and (proc.returncode == 0) is expect, (payload, proc.stdout[-1500:])
    if not expect:
        assert not out.exists() or not any(out.iterdir())
    return payload, out


def stl(path):
    with path.open("rb") as f:
        f.seek(80)
        count = int.from_bytes(f.read(4), "little")
        records = np.fromfile(f, dtype=[("n", "<f4", 3), ("xyz", "<f4", (3,3)), ("a", "<u2")])
    assert len(records) == count
    vertices = records["xyz"].astype(float)
    # Winding and normals on both independently placed boxes.
    normal = np.cross(vertices[:,1]-vertices[:,0], vertices[:,2]-vertices[:,0])
    assert np.all(np.einsum("ij,ij->i", normal, records["n"]) >= -1.e-8)
    return vertices.reshape(-1, 3)


def generic(folder):
    source = folder/"混合 重复实例.step"
    fixture(source)
    original = digest(source)
    manifest, _ = run("scan", source, folder)
    records = manifest["nodes"]
    blocks = [n for n in records if n["part_name"] == "Gauge 12x7x5"]
    wires = [n for n in records if n["part_name"] == "Guide line"]
    assert len(blocks) == 2 and len(wires) == 1 and not wires[0]["selectable"], records
    assert blocks[0]["definition"] == blocks[1]["definition"] and blocks[0]["id"] != blocks[1]["id"]
    assert manifest["sha256"] == original
    # Parent and a selected descendant: emit each eligible leaf exactly once.
    mesh, out = run("tessellate", source, folder, dict(sha256=original, ids=[records[0]["id"], blocks[0]["id"]]))
    assert len(mesh["meshes"]) == 4 and not any(m["id"] == wires[0]["id"] for m in mesh["meshes"])
    by_id = {m["id"]: m for m in mesh["meshes"]}
    corners = np.array(list(product((0, 12), (0, 7), (0, 5))))
    Rx = np.array([[1,0,0], [0,0,-1], [0,1,0]])
    parents = [(np.array([[0,-1,0], [1,0,0], [0,0,1]]), [30,10,-4]),
               (np.array([[0,0,-1], [0,1,0], [1,0,0]]), [-15,28,7])]
    errors, bounds = [], []
    for node, (rotation, pos) in zip(blocks, parents):
        want = (corners@Rx.T + [3, -2, 6])@rotation.T + pos
        matrix = np.array(node["transform"])
        np.testing.assert_allclose(corners@matrix[:3,:3].T + matrix[:3,3], want, atol=1.e-9)
        m = by_id[node["id"]]
        actual = np.unique(stl(out/m["file"]), axis=0)
        nearest = np.linalg.norm(actual[:,None]-want[None,:], axis=2)
        max_error = float(max(nearest.min(axis=0).max(), nearest.min(axis=1).max()))
        assert max_error < 1.e-6 and m["triangles"] == 12
        np.testing.assert_allclose(m["rgba"], [.8, .2, .1, 1.], atol=2.e-5)
        errors.append(max_error)
        bounds.append(m["bounds_mm"])
    invalid, _ = run("tessellate", source, folder, dict(sha256=original, ids=["1/999"]), expect=False)
    wire, _ = run("tessellate", source, folder, dict(sha256=original, ids=[wires[0]["id"]]), expect=False)
    stale, _ = run("tessellate", source, folder, dict(sha256="0"*64, ids=["1"]), expect=False)
    assert digest(source) == original
    return dict(tree_items=len(records), meshed_leaves=len(mesh["meshes"]), shared_definition=blocks[0]["definition"],
                instance_ids=[n["id"] for n in blocks], max_corner_error_mm=max(errors),
                block_bounds_mm=bounds, block_rgba=by_id[blocks[0]["id"]]["rgba"], wire=wire["error"],
                unknown=invalid["error"], changed_source=stale["error"])


def single(folder):
    p = folder/"英寸.stp"
    inch_box(p)
    first, _ = run("scan", p, folder)
    assert [n["kind"] for n in first["nodes"]] == ["part"] and first["source_units"] == ["INCH"]
    meshes, out = run("tessellate", p, folder, dict(ids=["1"], sha256=first["sha256"]))
    points = stl(out/meshes["meshes"][0]["file"])
    np.testing.assert_allclose(np.ptp(points, axis=0), [12, 7, 5], atol=1.e-6)
    bad = folder/"坏.step"
    bad.write_text("不是 CAD", encoding="utf-8")
    failed, _ = run("scan", bad, folder, expect=False)
    return dict(original_units=first["source_units"], output_units=meshes["units"],
                dimensions_mm=np.ptp(points, axis=0).tolist(), bad_file=failed["error"])


def styles(folder):
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Trsf, gp_Vec
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.Quantity import Quantity_Color, Quantity_TOC_sRGB
    from OCP.STEPCAFControl import STEPCAFControl_Writer
    from OCP.TCollection import TCollection_ExtendedString
    from OCP.TDocStd import TDocStd_Document
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopLoc import TopLoc_Location
    from OCP.XCAFDoc import XCAFDoc_DocumentTool, XCAFDoc_ColorSurf
    doc = TDocStd_Document(TCollection_ExtendedString("XCAF"))
    shapes = XCAFDoc_DocumentTool.ShapeTool_s(doc.Main())
    colors = XCAFDoc_DocumentTool.ColorTool_s(doc.Main())
    solid = BRepPrimAPI_MakeBox(12, 7, 5).Shape()
    block = shapes.AddShape(solid, False)
    faces = TopExp_Explorer(solid, TopAbs_FACE)
    for rgb in ([1,0,0], [0,0,1]):
        colors.SetColor(shapes.AddSubShape(block, faces.Current()), Quantity_Color(*rgb, Quantity_TOC_sRGB), XCAFDoc_ColorSurf)
        faces.Next()
    parent = shapes.NewShape()
    shapes.AddComponent(parent, block, TopLoc_Location())
    placement = gp_Trsf()
    placement.SetTranslation(gp_Vec(30, 0, 0))
    other = shapes.AddComponent(parent, block, TopLoc_Location(placement))
    colors.SetColor(other, Quantity_Color(0,1,0,Quantity_TOC_sRGB), XCAFDoc_ColorSurf)
    shapes.UpdateAssemblies()
    writer = STEPCAFControl_Writer()
    path = folder/"实例与面色.stp"
    assert writer.Transfer(doc) and writer.Write(str(path)) == IFSelect_RetDone
    scan, _ = run("scan", path, folder)
    first, second = [n for n in scan["nodes"] if n["kind"] == "part"]
    assert len(first["face_colors"]) == 2 and first["color_source"] == "mixed_faces"
    assert second["color_source"] == "instance" and first["definition"] == second["definition"]
    np.testing.assert_allclose(second["rgba"], [0,1,0,1], atol=1e-7)
    return dict(part_face_colors=first["face_colors"], instance_override=second["rgba"])


def v1(folder, source):
    from time import monotonic
    sha = digest(source)
    started = monotonic()
    catalog, _ = run("scan", source, folder)
    seconds = monotonic()-started
    nodes = catalog["nodes"]
    root = next(n for n in nodes if n["parent"] is None)
    groups = [n for n in nodes if n["parent"] == root["id"]]
    assert root["solids"] == 170 and [n["solids"] for n in groups] == [43,51,14,17,45]
    base = next(n for n in nodes if n["part_name"].startswith("底座方板"))
    started = monotonic()
    parts, out = run("tessellate", source, folder, dict(sha256=sha, ids=[root["id"]]))
    export_seconds = monotonic()-started
    assert len(parts["meshes"]) == sum(n["kind"] == "part" for n in nodes) == 170
    assert all(m["triangles"] > 0 and (out/m["file"]).stat().st_size == 84+50*m["triangles"] for m in parts["meshes"])
    splits = [m["periodic_face_split"] for m in parts["meshes"] if m["periodic_face_split"]]
    assert splits and max(s["difference_volume_mm3"] for s in splits) < 1.e-6
    base_mesh = next(m for m in parts["meshes"] if m["id"] == base["id"])
    xyz = stl(out/base_mesh["file"])
    dims = np.ptp(xyz, axis=0)
    np.testing.assert_allclose(np.sort(dims), [2.5,100,100], atol=1.e-5)
    result = folder/"取消结果.json"
    proc = subprocess.Popen([sys.executable, "-m", "studio.step_worker", "scan", str(source), str(result)],
                            cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        try:
            proc.wait(timeout=.5)
        except subprocess.TimeoutExpired:
            proc.kill()
        proc.communicate(timeout=10)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    assert proc.returncode != 0 and not result.exists() and digest(source) == sha
    return dict(source=source.name, sha256=sha, nodes=len(nodes), groups=[n["solids"] for n in groups],
                solids=root["solids"], faces=root["faces"], scan_process_s=round(seconds, 3),
                exported_meshes=len(parts["meshes"]), total_triangles=sum(m["triangles"] for m in parts["meshes"]),
                tessellate_process_s=round(export_seconds,3), base_triangles=base_mesh["triangles"], base_xyz_extents_mm=dims.tolist(),
                period_seam_parts=len(splits), max_volume_difference_mm3=max(s["difference_volume_mm3"] for s in splits),
                interrupted_worker_exit=proc.returncode, interrupted_result_exists=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--v1", type=Path, help="外部原版 B125 整机单文件 STEP")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="STEP 验收 ") as tmp:
        folder = Path(tmp)
        report = dict(mixed=generic(folder), single=single(folder), styles=styles(folder))
        if args.v1:
            report["v1"] = v1(folder, args.v1.resolve(strict=True))
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.report:
        args.report.write_text(text+"\n", encoding="utf-8")
    print(text)
