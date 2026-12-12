"""Offline extraction from the final V1 STEP. OCP is only needed by this script."""
import argparse
from collections import defaultdict
import json
import os
from pathlib import Path
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from studio import cad_mass as cm
from studio.project import Project


AXES = np.array([[1., 0., 0.], [0., 0., -1.], [0., 1., 0.]])
ORIGINS_CAD_MM = {"mount": [0, 0, 0], "first_link": [0, 0, 0], "tool_link": [-100, 0, 0]}


def occurrences(step):
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.STEPCAFControl import STEPCAFControl_Reader
    from OCP.TCollection import TCollection_ExtendedString
    from OCP.TDataStd import TDataStd_Name
    from OCP.TDF import TDF_Label
    from OCP.TDocStd import TDocStd_Document
    from OCP.XCAFDoc import XCAFDoc_DocumentTool
    try:
        from OCP.TDF import TDF_LabelSequence as Seq
    except ImportError:
        from OCP.collections import Sequence_TDF_Label as Seq
    reader = STEPCAFControl_Reader()
    reader.SetNameMode(True)
    doc = TDocStd_Document(TCollection_ExtendedString("XCAF"))
    if reader.ReadFile(str(step)) != IFSelect_RetDone or not reader.Transfer(doc):
        raise ValueError("STEP 装配读取失败")
    st = XCAFDoc_DocumentTool.ShapeTool_s(doc.Main())
    def referred(label):
        out = TDF_Label()
        return out if st.GetReferredShape_s(label, out) else label
    def name(label):
        a = TDataStd_Name()
        return a.Get().ToExtString() if label.FindAttribute(TDataStd_Name.GetID_s(), a) else ""
    def children(label):
        seq = Seq()
        st.GetComponents_s(referred(label), seq)
        return [seq.Value(i+1) for i in range(seq.Length())]
    roots = Seq()
    st.GetFreeShapes(roots)
    assert roots.Length() == 1
    root = roots.Value(1)
    groups = children(root)
    assert [len(children(g)) for g in groups] == [43, 51, 14, 17, 45]
    for g, group in enumerate(groups):
        parent_location = st.GetLocation_s(root).Multiplied(st.GetLocation_s(group))
        for idx, occurrence in enumerate(children(group)):
            # GetShape_s(instance) already contains its own leaf placement.
            shape = st.GetShape_s(occurrence).Moved(parent_location)
            yield g, idx, name(referred(group)), name(referred(occurrence)), shape


def measured(shape):
    from OCP.BRep import BRep_Tool
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    from OCP.TopAbs import TopAbs_SOLID, TopAbs_SHELL
    from OCP.TopExp import TopExp_Explorer
    def shapes(kind):
        it = TopExp_Explorer(shape, kind)
        while it.More():
            yield it.Current()
            it.Next()
    solids = list(shapes(TopAbs_SOLID))
    shells = list(shapes(TopAbs_SHELL))
    if len(solids) != 1 or not shells or not all(BRep_Tool.IsClosed_s(s) for s in shells):
        raise ValueError("实体数或闭壳检查不通过")
    if not BRepCheck_Analyzer(shape).IsValid():
        raise ValueError("BRepCheck 实体拓扑/几何检查不通过")
    prop = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, prop, 1e-8, True, False)
    if prop.Mass() <= 0:
        raise ValueError("有向体积非正")
    return prop


def convert(props, rotation, origin):
    m = props.MatrixOfInertia()
    tensor = np.array([[m.Value(i+1, j+1) for j in range(3)] for i in range(3)])
    out = rotation @ tensor @ rotation.T*1e-15
    cm.require_tensor(out)
    center = rotation @ (np.array(props.CentreOfMass().Coord())-origin)*.001
    return dict(volume_m3=props.Mass()*1e-9, center_m=center.tolist(), unit_inertia_m5=cm.six_elements(out))


def box_check():
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt
    dims = np.array([20., 30., 40.])
    lower = np.array([90., -15., 43.])
    shape = BRepPrimAPI_MakeBox(gp_Pnt(*lower), *dims).Shape()
    rad = .6
    rotation = np.array([[np.cos(rad), -np.sin(rad), 0], [np.sin(rad), np.cos(rad), 0], [0, 0, 1.]])
    origin = np.array([10, 7, -8])
    found = convert(measured(shape), rotation, origin)
    mass = dims.prod()*1e-9
    diag = mass*(sum(dims**2)-dims**2)*1e-6/12
    expected = rotation @ np.diag(diag) @ rotation.T
    np.testing.assert_allclose(found["volume_m3"], mass, rtol=1e-10)
    np.testing.assert_allclose(found["center_m"], rotation@(lower + dims/2-origin)*.001, atol=1e-12)
    np.testing.assert_allclose(cm.tensor(found["unit_inertia_m5"]), expected, atol=1e-20, rtol=1e-10)
    return dict(dims_mm=dims.tolist(), rotation_rad=rad, **found,
                max_analytic_tensor_error_m5=float(np.max(np.abs(cm.tensor(found["unit_inertia_m5"])-expected))))


def main():
    arg = argparse.ArgumentParser(description=__doc__)
    arg.add_argument("--step", type=Path, default=ROOT.parent/"二轴机械臂_整机_微张夹爪_B125_下挂座53.5mm.step")
    arg.add_argument("--ocp-dir", type=Path, default=Path(os.environ.get("TEMP", "."))/"armC_ocp_20261202")
    arg.add_argument("--out", type=Path, default=ROOT/"examples/V1_B125"/cm.CATALOG)
    arg.add_argument("--report", type=Path, default=ROOT/"evidence/cad-mass-extraction.json")
    args = arg.parse_args()
    if args.ocp_dir.is_dir():
        sys.path.insert(0, str(args.ocp_dir))
    import OCP
    from OCP.GProp import GProp_GProps
    previous = json.loads((ROOT/"evidence/v1-cad.json").read_text("utf8"))
    sha = cm.digest(args.step.read_bytes())
    if sha != previous["sha256"]:
        raise ValueError("STEP 指纹与本工程已核对动组的装配不符。")
    mixed = {r["index"]: r for r in previous["mixed_J1_group"]}
    project = Project.open(ROOT/"examples/V1_B125")
    catalog = dict(schema="armstudio.step-moments/1", source=args.step.name, source_sha256=sha,
                   model_signature=cm.model_signature(project), ocp=OCP.__version__,
                   rotation_cad_to_body=AXES.tolist(), origin_cad_mm=ORIGINS_CAD_MM, parts=[])
    sums = defaultdict(GProp_GProps)
    comparison_inputs = {}
    for group, i, group_name, name, shape in occurrences(args.step):
        if group == 1:
            assert mixed[i]["name"] == name
            stage = mixed[i]["stage"]
        else:
            stage = {0: 0, 2: 1, 3: 1, 4: 2}[group]
        body = list(ORIGINS_CAD_MM)[stage]
        key = f"G{group+1}-{i+1:03}"
        part = dict(id=key, body=body, group=group_name, name=name)
        try:
            prop = measured(shape)
            part.update(convert(prop, AXES, ORIGINS_CAD_MM[body]))
            density = 800. + i*17.
            sums[body].Add(prop, density)
            comparison_inputs[key] = cm.entry("density_kg_m3", density, "算术复核用假设")
        except ValueError as exc:
            part["problem"] = str(exc)
        catalog["parts"].append(part)
    sums_report = {}
    reports = cm.results(catalog, comparison_inputs)
    for body, prop in sums.items():
        assembled = convert(prop, AXES, ORIGINS_CAD_MM[body])
        report = reports[body]
        np.testing.assert_allclose(report["mass_kg"], assembled["volume_m3"], rtol=1e-10)
        np.testing.assert_allclose(report["center_m"], assembled["center_m"], atol=2e-12)
        a, b = np.array(report["inertia_kg_m2"]), np.array(assembled["unit_inertia_m5"])
        np.testing.assert_allclose(a, b, atol=1e-13, rtol=1e-9)
        sums_report[body] = dict(parts=report["total"], valid=report["included"],
                                 volume_cm3=sum(p.get("volume_m3", 0)*1e6 for p in catalog["parts"] if p["body"]==body),
                                 max_direct_ocp_error_kg_m2=float(np.max(np.abs(a-b))))
    evidence = dict(source=sha, ocp=OCP.__version__, box=box_check(), by_body=sums_report,
                    missing={p["id"]:p["problem"] for p in catalog["parts"] if p.get("problem")})
    cm.atomic_write(args.out, cm.pack(catalog))
    cm.atomic_write(args.report, cm.pack(evidence))
    print(json.dumps(evidence, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
