"""Read-only STEP/XDE occurrences. All geometry returned here uses assembly-world millimetres."""
from collections import Counter
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import numpy as np
from OCP.BRep import BRep_Tool
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.collections import Sequence_TCollection_AsciiString, Sequence_TDF_Label
from OCP.IFSelect import IFSelect_RetDone
from OCP.Quantity import Quantity_ColorRGBA, Quantity_TOC_sRGB
from OCP.STEPCAFControl import STEPCAFControl_Reader
from OCP.TCollection import TCollection_AsciiString, TCollection_ExtendedString
from OCP.TDataStd import TDataStd_Name
from OCP.TDF import TDF_Label, TDF_Tool
from OCP.TDocStd import TDocStd_Document
from OCP.TopAbs import TopAbs_FACE, TopAbs_REVERSED, TopAbs_SOLID
from OCP.TopoDS import TopoDS
from OCP.TopExp import TopExp_Explorer
from OCP.TopLoc import TopLoc_Location
from OCP.XCAFDoc import XCAFDoc_ColorGen, XCAFDoc_ColorSurf, XCAFDoc_DocumentTool


def file_digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _name(label):
    attr = TDataStd_Name()
    return attr.Get().ToExtString() if label.FindAttribute(TDataStd_Name.GetID_s(), attr) else ""


def _entry(label):
    text = TCollection_AsciiString()
    TDF_Tool.Entry_s(label, text)
    return text.ToCString()


def _labels(seq):
    return (seq.Value(i) for i in range(1, seq.Length()+1))


def _subshapes(shape, kind):
    it = TopExp_Explorer(shape, kind)
    while it.More():
        yield it.Current()
        it.Next()


def _color(lookup, obj):
    rgba = Quantity_ColorRGBA()
    for kind in (XCAFDoc_ColorSurf, XCAFDoc_ColorGen):
        if lookup(obj, kind, rgba):
            return tuple(rgba.GetRGB().Values(Quantity_TOC_sRGB)) + (rgba.Alpha(),)
    return None


def _matrix(location):
    t = location.Transformation()
    return [[float(t.Value(row, col)) for col in range(1, 5)] for row in range(1, 4)] + [[0., 0., 0., 1.]]


class StepAssembly:
    def __init__(self, path, expected_hash=None):
        self.path = Path(path).resolve(strict=True)
        if self.path.suffix.lower() not in {".stp", ".step"} or not self.path.is_file():
            raise ValueError("请选择存在的 STEP (.step/.stp) 文件")
        digest = file_digest(self.path)
        if expected_hash is not None and expected_hash != digest:
            raise ValueError("STEP 文件自扫描后已改变，请重新读取装配树")
        self.doc = TDocStd_Document(TCollection_ExtendedString("XCAF"))
        reader = STEPCAFControl_Reader()
        reader.SetNameMode(True)
        reader.SetColorMode(True)
        reader.SetSHUOMode(True)
        if reader.ReadFile(str(self.path)) != IFSelect_RetDone:
            raise ValueError("Open CASCADE 无法读取 STEP 文件，请检查格式和完整性")
        reader.ChangeReader().SetSystemLengthUnit(1.)  # OCCT's STEP length factor is mm per unit
        units = Sequence_TCollection_AsciiString()
        reader.Reader().FileUnits(units, Sequence_TCollection_AsciiString(), Sequence_TCollection_AsciiString())
        if not reader.Transfer(self.doc):
            raise ValueError("STEP 几何或装配传输失败")
        if not reader.ExternFiles().IsEmpty():
            raise ValueError("此 STEP 引用外部零件文件。请从 CAD 导出包含全部几何的单文件装配后再读取")
        if file_digest(self.path) != digest:
            raise ValueError("STEP 文件在读取过程中发生变化，请重新读取")
        self.shapes = XCAFDoc_DocumentTool.ShapeTool_s(self.doc.Main())
        self.colors = XCAFDoc_DocumentTool.ColorTool_s(self.doc.Main())
        self.records = []
        self.parts = {}
        self._definitions = {}
        roots = Sequence_TDF_Label()
        self.shapes.GetFreeShapes(roots)
        for i, root in enumerate(_labels(roots), 1):
            self._visit(root, str(i), None, TopLoc_Location(), None, set())
        if not self.records:
            raise ValueError("STEP 中没有可读的形状或装配根节点")
        self.manifest = dict(ok=True, sha256=digest, units="mm", source_name=self.path.name,
                             source_units=[u.ToCString() for u in _labels(units)], nodes=self.records)

    def _definition(self, key, shape):
        if key not in self._definitions:
            colors = Counter()
            faces = 0
            for face in _subshapes(shape, TopAbs_FACE):
                faces += 1
                rgba = _color(self.colors.GetColor, face)
                if rgba:
                    colors[rgba] += 1
            self._definitions[key] = (faces, sum(1 for _ in _subshapes(shape, TopAbs_SOLID)), colors)
        return self._definitions[key]

    def _visit(self, occurrence, key, parent, parent_loc, inherited_color, ancestors):
        st = self.shapes
        ref = TDF_Label()
        if not st.GetReferredShape_s(occurrence, ref):
            ref = occurrence
        definition = _entry(ref)
        if definition in ancestors:
            raise ValueError("STEP 装配出现循环引用，无法确定实例变换")
        children = Sequence_TDF_Label()
        st.GetComponents_s(ref, children)
        assembly = children.Length() > 0
        world = parent_loc.Multiplied(st.GetLocation_s(occurrence))
        part_name = _name(ref)
        occurrence_name = _name(occurrence)
        name = occurrence_name or part_name or ("装配 " if assembly else "分件 ") + key
        color = _color(self.colors.GetColor_s, occurrence)
        source = "instance" if color and st.IsReference_s(occurrence) else "definition"
        if st.IsReference_s(occurrence):
            shape = st.GetShape_s(occurrence)
            if not shape.IsNull():
                styled = _color(self.colors.GetInstanceColor, shape.Moved(parent_loc))
                if styled:
                    color, source = styled, "instance"
        if not color:
            color = _color(self.colors.GetColor_s, ref)
            source = "definition"
        if not color:
            color, source = inherited_color, "ancestor" if inherited_color else "none"
        node = dict(id=key, parent=parent, name=name, instance_name=occurrence_name, part_name=part_name,
                    definition=definition, kind="assembly" if assembly else "part", transform=_matrix(world),
                    rgba=color, color_source=source, face_colors=[], faces=0, solids=0, selectable=False)
        self.records.append(node)
        if assembly:
            for i, child in enumerate(_labels(children), 1):
                entry = self._visit(child, f"{key}/{i}", key, world, color, ancestors | {definition})
                for field in ("faces", "solids"):
                    node[field] += entry[field]
        else:
            local_shape = st.GetShape_s(ref)
            occurrence_shape = st.GetShape_s(occurrence)
            if not occurrence_shape.IsNull() and not local_shape.IsNull():
                # GetShape(component) includes that reference placement. Apply only its parents.
                shape = occurrence_shape.Moved(parent_loc)
                faces, solids, palette = self._definition(definition, local_shape)
                node.update(faces=faces, solids=solids, transform=_matrix(shape.Location()),
                            face_colors=[list(c) for c in palette])
                if not color and palette:
                    node.update(rgba=palette.most_common(1)[0][0],
                                color_source="face" if len(palette) == 1 else "mixed_faces")
                if faces:
                    self.parts[key] = shape
        node["selectable"] = bool(node["faces"])
        return node

    def tessellate(self, ids, output, linear_mm=.15, angular_rad=.35):
        if (not isinstance(ids, list) or not ids or not all(isinstance(v, str) for v in ids)):
            raise ValueError("请选择一个或多个出现项 ID")
        selected = set(ids)
        nodes = {n["id"]: n for n in self.records}
        unknown = selected - nodes.keys()
        if unknown:
            raise ValueError("装配树中没有出现项 " + ", ".join(sorted(unknown)))
        for value, label in ((linear_mm, "线偏差（mm）"), (angular_rad, "角偏差（rad）")):
            if type(value) not in (int, float) or not np.isfinite(value) or value <= 0:
                raise ValueError(label + "必须是正的有限数")
        if angular_rad > np.pi:
            raise ValueError("角偏差不能大于 π rad")
        # Mark descendants in tree order, so selecting a parent and leaf never duplicates a file.
        parts = []
        for key, node in nodes.items():
            if node["parent"] in selected:
                selected.add(key)
            if key in selected and key in self.parts:
                parts.append(key)
        if not parts:
            raise ValueError("所选出现项没有可三角化的面（仅有曲线、点或空装配）")
        output = Path(output).resolve()
        output.mkdir(parents=True, exist_ok=True)
        if any(output.iterdir()):
            raise ValueError("请提供一个空的选件网格输出目录")
        batch = "meshes-" + uuid4().hex
        meshes = []
        with TemporaryDirectory(dir=output, prefix=".step-") as temp:
            stage = Path(temp)
            for key in parts:
                shape = self.parts[key]
                node = nodes[key]
                filename = "part-" + key.replace("/", "-") + ".stl"
                dest = stage/filename
                try:
                    drawable, split = _triangulate(shape, linear_mm, angular_rad)
                    count, bounds = _write_stl(drawable, dest)
                except (ValueError, RuntimeError) as exc:
                    raise ValueError(f"出现项 {key}（{node['name']}）网格转换失败。{exc}") from exc
                meshes.append(dict(id=key, name=node["name"], part_name=node["part_name"],
                                   file=batch+"/"+filename, rgba=node["rgba"], color_source=node["color_source"],
                                   face_colors=node["face_colors"], triangles=count, bounds_mm=bounds,
                                   periodic_face_split=split))
            stage.rename(output/batch)
        return dict(ok=True, units="mm", sha256=self.manifest["sha256"], meshes=meshes,
                    linear_mm=linear_mm, angular_rad=angular_rad)


def _triangulate(shape, linear, angular):
    def complete(s):
        mesher = BRepMesh_IncrementalMesh(s, linear, False, angular, False)
        if not mesher.IsDone():
            return False
        for raw in _subshapes(s, TopAbs_FACE):
            mesh = BRep_Tool.Triangulation_s(TopoDS.Face(raw), TopLoc_Location())
            if mesh is None or mesh.NbTriangles() == 0:
                return False
        return True

    if complete(shape):
        return shape, None
    # A valid periodic conical face can fail at its parameter seam. Split the copied
    # B-rep, rather than dropping a face or independently fanning its boundary points.
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Copy
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    from OCP.ShapeUpgrade import ShapeUpgrade_ShapeDivideClosed
    divider = ShapeUpgrade_ShapeDivideClosed(BRepBuilderAPI_Copy(shape).Shape())
    if not divider.Perform() or not complete(divider.Result()):
        raise ValueError("存在未能完整三角化的曲面，请在 CAD 中检查或重新导出该分件")
    split = divider.Result()
    verification = {}
    properties = [("area_mm2", BRepGProp.SurfaceProperties_s)]
    if any(True for _ in _subshapes(shape, TopAbs_SOLID)):
        properties.append(("volume_mm3", BRepGProp.VolumeProperties_s))
    for label, measure in properties:
        old, new = GProp_GProps(), GProp_GProps()
        measure(shape, old)
        measure(split, new)
        delta = abs(new.Mass() - old.Mass())
        delta_center = new.CentreOfMass().Distance(old.CentreOfMass())
        if delta > max(1e-7, abs(old.Mass())*1e-8) or delta_center > 1.e-6:
            raise ValueError("拆分周期曲面后几何量发生变化，请检查 CAD 曲面")
        verification["difference_"+label] = delta
        verification["center_difference_"+label+"_mm"] = delta_center
    return split, verification


def _write_stl(shape, path):
    # OCCT's native STL writer loses some Windows Unicode paths. Emit binary records
    # directly to a Python file and apply the full location returned for each face.
    record = np.dtype([("normal", "<f4", 3), ("v", "<f4", (3,3)), ("attr", "<u2")])
    lower, upper = np.full(3, np.inf), np.full(3, -np.inf)
    count = 0
    with path.open("xb") as stream:
        stream.write(b"ArmStudio STEP, assembly coordinates in mm".ljust(80, b"\0") + bytes(4))
        for raw in _subshapes(shape, TopAbs_FACE):
            face, loc = TopoDS.Face(raw), TopLoc_Location()
            mesh = BRep_Tool.Triangulation_s(face, loc)
            if mesh is None:
                raise ValueError("分件含无法三角化的面，请在 CAD 中检查该曲面")
            T = np.asarray(_matrix(loc))
            points = np.asarray([mesh.Node(i).Coord() for i in range(1, mesh.NbNodes()+1)])
            indices = np.asarray([mesh.Triangle(i).Get() for i in range(1, mesh.NbTriangles()+1)], dtype=int)
            if not indices.size:
                continue
            if (face.Orientation() == TopAbs_REVERSED) != (np.linalg.det(T[:3,:3]) < 0):
                indices = indices[:, [0,2,1]]
            vertices = ((points @ T[:3,:3].T + T[:3,3])[indices-1]).astype("<f4")
            if not np.isfinite(vertices).all():
                raise ValueError("选件坐标超出 STL 可以表示的范围")
            # Use the coordinates that are actually written to detect collapsed triangles.
            v = vertices.astype(float)
            normal = np.cross(v[:,1]-v[:,0], v[:,2]-v[:,0])
            length = np.linalg.norm(normal, axis=1)
            keep = length > 0
            if not keep.any():
                continue
            part = np.zeros(int(keep.sum()), dtype=record)
            part["v"], part["normal"] = vertices[keep], normal[keep]/length[keep,None]
            lower = np.minimum(lower, part["v"].min(axis=(0,1)))
            upper = np.maximum(upper, part["v"].max(axis=(0,1)))
            stream.write(part.tobytes())
            count += len(part)
        if not count:
            raise ValueError("选件没有可写入 STL 的非退化三角形")
        stream.seek(80)
        stream.write(count.to_bytes(4, "little"))
    return count, [lower.tolist(), upper.tolist()]
