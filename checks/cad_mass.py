"""Portable STEP mass workflow verification, no OCCT or source photos/models required."""
import json
import os
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch
import xml.etree.ElementTree as ET

import mujoco
import numpy as np
from PySide6 import QtGui as G, QtWidgets as W

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from studio import cad_mass as cm
from studio.project import Project
from studio.ui import MainWindow


def rejects(fn):
    try:
        fn()
    except (ValueError, OSError):
        return
    raise AssertionError("应拒绝这组输入")


def analytic():
    parts = []
    dims = np.array([.02,.03,.04])
    volume = dims.prod()
    shape = np.diag((sum(dims**2)-dims**2)/12)
    for key, c in (("left",[0,0,0]),("right",[.12,.08,0])):
        parts.append(dict(id=key, body="link", center_m=c, volume_m3=volume,
                          unit_inertia_m5=cm.six_elements(shape*volume)))
    # Two offset identical boxes with unequal masses. Reduced mass form is an
    # independent closed-form check, including sign of the xy product.
    inputs = dict(left=cm.entry("mass_g",120,"解析校验"), right=cm.entry("density_kg_m3",.24/volume,"解析校验"))
    r = cm.combine(parts, inputs)
    np.testing.assert_allclose(r["mass_kg"], .36)
    np.testing.assert_allclose(r["center_m"], [.08,.08*2/3,0])
    expected = .36*shape+.08*np.array([[.08**2,-.12*.08,0],[-.12*.08,.12**2,0],[0,0,.12**2+.08**2]])
    np.testing.assert_allclose(cm.tensor(r["inertia_kg_m2"]), expected, atol=1e-18)
    assert not cm.combine(parts, {})["complete"]
    invalid = [dict(p, problem="未闭合 STEP") for p in parts]
    assert cm.combine(invalid,inputs)["missing"] == ["left","right"]
    excluded = cm.combine(parts,{**inputs,"left":cm.entry("excluded",None,"示例中无此零件")})
    assert excluded["complete"] and excluded["excluded"] == ["left"]
    group = cm.distribute_group_mass(parts, 84, "测试合称")
    np.testing.assert_allclose(cm.combine(parts,group)["mass_kg"],.084)
    assert all("left, right" in e["note"] for e in group.values())
    rejects(lambda:cm.distribute_group_mass([parts[0],dict(parts[1],body="other")],84,"跨关节"))
    for v in (0,-1,float("nan"),float("inf"),True):
        rejects(lambda:cm.entry("mass_g",v,"输入验证"))
    rejects(lambda:cm.entry("density_kg_m3",1000,""))
    return dict(mass_kg=r["mass_kg"], center_m=r["center_m"], inertia_kg_m2=r["inertia_kg_m2"])


def mesh_witness(project, catalog):
    names = json.loads((ROOT/"assets/assembly/parts.json").read_text("utf8"))
    report = []
    for body, file in (("mount","s0_b5c2cc"),("first_link","s1_76818a"),("tool_link","s2_698490")):
        data = (project.root/"robot/meshes"/(file+".stl")).read_bytes()
        group = names[cm.digest(data)]
        assert list(group.values()) == [1]
        row, = (p for p in catalog["parts"] if p["name"] in group and p["body"]==body)
        dtype = [("n","<f4",3),("v","<f4",(3,3)),("a","<u2")]
        tri = np.frombuffer(data,dtype,offset=84)["v"].astype(float)
        counts = np.einsum("ij,ij->i",tri[:,0],np.cross(tri[:,1],tri[:,2]))/6.
        volume = counts.sum()
        center = np.average(tri.sum(axis=1)/4,axis=0,weights=counts)
        error_mm = float(np.linalg.norm(center-row["center_m"])*1e3)
        error_volume = float(abs(volume/row["volume_m3"]-1))
        assert error_volume < .012 and error_mm < .15,(row["name"], error_volume,error_mm)
        report.append(dict(body=body, part=row["name"], relative_STL_volume_error=error_volume, centroid_error_mm=error_mm))
    return report


def run(tmp, app):
    source = Project.open(ROOT/"examples/V1_B125")
    p = source.save_as(tmp/"一代 称重源")
    baseline = {k:v.read_bytes() for k,v in ((k,p.root/k) for k in (p.data["robot"],"project.json",cm.CATALOG))}
    catalog = cm.load_catalog(p)
    witnesses = mesh_witness(p,catalog)
    host = MainWindow(p)
    host.physics_timer.stop()
    host.display_timer.stop()
    host.findChild(G.QAction,"action_cad_mass").trigger()
    win = host.workbenches["cad_mass"]
    app.processEvents()
    assert win.controls.isEnabled() and not win.inputs and not win.apply.isEnabled()
    win.body.setCurrentText("tool_link")
    win.all_visible.click()
    win.value.setValue(1250)
    win.assign.click()
    assert not win.inputs and "依据" not in win.status.text() and "来源" in win.status.text()
    win.note.setText("演算假设，所有选中分件使用 1250 kg/m³")
    win.assign.click()
    assert win.reports["tool_link"]["complete"] and win.apply.isEnabled()
    win.filter.setText("夹爪掌部")
    assert len(win.visible) == 1
    pkey = win.visible[0]["id"]
    win.all_visible.click()
    win.mode.setCurrentIndex(win.mode.findData("mass_g"))
    win.value.setValue(22.5)
    win.note.setText("测试输入 22.5 g，无实物称重记录")
    win.assign.click()
    assert win.inputs[pkey]["kind"] == "mass_g"
    report = win.reports["tool_link"]
    win.filter.clear()
    row = next(i for i,p in enumerate(win.visible) if p["id"]==pkey)
    win.table.selectRow(row)
    win.table.scrollToItem(win.table.item(row,1),W.QAbstractItemView.PositionAtCenter)
    app.processEvents()
    assert win.grab().save(str(ROOT/"evidence/cad-mass-window.png"))
    draft = tmp/"演算.mass.json"
    with patch.object(W.QFileDialog,"getSaveFileName",return_value=(str(draft),"")):
        win.save.click()
    assert cm.read_inputs(draft,catalog)==win.inputs
    rejects(lambda: cm.read_inputs(draft,{**catalog,"source_sha256":"0"*64}))
    rejects(lambda: cm.save_version(p,catalog,win.inputs,["first_link"],tmp/"不可生成"))
    dest = tmp/"个人 工程"
    dest.mkdir()
    with patch.object(win,"choose_bodies",return_value=["tool_link"]), \
            patch.object(W.QFileDialog,"getExistingDirectory",return_value=str(dest)), \
            patch.object(W.QMessageBox,"question",return_value=W.QMessageBox.Cancel):
        win.apply.click()
    assert not list(dest.iterdir())
    with patch.object(win,"choose_bodies",return_value=["tool_link"]), \
            patch.object(W.QFileDialog,"getExistingDirectory",return_value=str(dest)), \
            patch.object(W.QMessageBox,"question",return_value=W.QMessageBox.Yes):
        win.apply.click()
    assert (dest/"project.json").exists(), win.status.text()
    relocated = tmp/"迁移 工程"
    shutil.move(dest,relocated)
    clone=Project.open(relocated)
    assert cm.load_catalog(clone)==catalog and cm.read_inputs(clone.root/cm.INPUTS,catalog)==win.inputs
    assert all((p.root/k).read_bytes()==v for k,v in baseline.items())
    assert not (p.root/cm.INPUTS).exists()
    old = mujoco.MjModel.from_xml_path(str(p.root/p.data["robot"]))
    model = mujoco.MjModel.from_xml_path(str(clone.root/clone.data["robot"]))
    b = model.body("tool_link").id
    rotation = np.empty(9)
    mujoco.mju_quat2Mat(rotation, model.body_iquat[b])
    R = rotation.reshape(3,3)
    actual = R @ np.diag(model.body_inertia[b]) @ R.T
    np.testing.assert_allclose(model.body_mass[b], report["mass_kg"], rtol=1e-11)
    np.testing.assert_allclose(model.body_ipos[b], report["center_m"], atol=1e-13)
    error = float(np.max(np.abs(actual-cm.tensor(report["inertia_kg_m2"]))))
    assert error < 1e-9, error
    assert model.body_mass[model.body("first_link").id]==old.body_mass[old.body("first_link").id]
    xml = clone.root/clone.data["robot"]
    tree = ET.parse(xml)
    tree.find(".//body[@name='tool_link']").set("pos","-.105 0 0")
    tree.write(xml,encoding="utf-8")
    rejects(lambda:cm.load_catalog(clone))
    host.close()
    return dict(model_catalog_survived_migration=True, source_bytes_preserved=True,
                refused_changed_link_frame=True, declined_apply_kept_empty_dest=True,
                other_links_preserved=True, mesh_witnesses=witnesses, example_test_assumption=report,
                compiled_mass_kg=float(model.body_mass[b]), compiled_tensor_max_error_kg_m2=error)


if __name__=="__main__":
    app = W.QApplication.instance() or W.QApplication([])
    if os.environ.get("QT_QPA_PLATFORM")=="offscreen" and Path("C:/Windows/Fonts/msyh.ttc").is_file():
        G.QFontDatabase.addApplicationFont("C:/Windows/Fonts/msyh.ttc")
        app.setFont(G.QFont("Microsoft YaHei",9))
    with TemporaryDirectory() as tmp:
        result = dict(analytic_parallel_axis=analytic(), gui=run(Path(tmp), app))
    cm.atomic_write(ROOT/"evidence/cad-mass.json",cm.pack(result))
    print("PASS",result["gui"]["compiled_tensor_max_error_kg_m2"])
