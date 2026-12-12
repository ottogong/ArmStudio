"""用编译后的几何和可选的 STEP 分项清单复验四档 V2，包含普通 Qt 另存入口。"""
import argparse
import csv
from hashlib import sha256
import io
import json
from math import cos, degrees, radians, sin
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch
import xml.etree.ElementTree as ET
from zipfile import ZipFile

import numpy as np

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
from studio.control import Session
from studio.example_workspace import copy_template
from studio.project import Project
from studio.v2_layout import Layout, inspect_layout, save_variant


def file_map(root):
    return {f.relative_to(root): sha256(f.read_bytes()).hexdigest() for f in root.rglob("*") if f.is_file()}


def ledger_check(source):
    """Recombine each normalized STEP inertia about the *new* assembly center."""
    with ZipFile(source/"output/Arm500_R2_结构审查复算附件.zip") as z:
        raw = z.read("data/component_ledger.csv")
        solids = json.loads(z.read("data/step_instances.json"))
    rows = [row for row in csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))) if row["group"] == "L1"]
    parts = json.loads((source/"cad/assembly_access.json").read_bytes())[
        "index_length_mm_max_socket_vs_moving_rail_and_yoke_overlap_mm3"]
    assert parts == {"290": 0., "300": 0., "310": 0., "320": 0.}
    a = radians(30)
    R = np.array([[cos(a), -sin(a), 0], [sin(a), cos(a), 0], [0, 0, 1]])
    mass = np.array([float(r["m"]) for r in rows]) * .001
    errors = []
    for length in (290, 300, 310, 320):
        xyz = np.array([[float(r[k]) for k in ("X", "Y", "Z")] for r in rows])
        xyz[:, 2] -= 152
        for i, row in enumerate(rows):
            # The two anchors on the 200 mm rail are at x=177 and 209 mm.
            # Everything past x=160 plus the rail slides. The harness is at x=155.
            if xyz[i, 0] > 160 or row["name"] == "L1_LCF6_2020_200":
                xyz[i, 0] += length - 300
        xyz *= .001
        center = np.average(xyz, axis=0, weights=mass)
        I = np.zeros((3, 3))
        for r, m, distance in zip(rows, mass, xyz-center):
            if r["name"] in solids:
                solid = solids[r["name"]]
                I += m * 1e-6 * (R.T @ np.array(solid["inertia"]) @ R) / solid["v"]
            I += m * ((distance @ distance) * np.eye(3) - np.outer(distance, distance))
        estimated_center, estimated_I = Layout(length, (0, -150, 0)).inertia()
        np.testing.assert_allclose(estimated_center, center, atol=1e-10)
        errors.append(float(abs(estimated_I - I).max()))
    assert max(errors) < 1e-12
    return dict(ledger_sha256=sha256(raw).hexdigest(), upper_rows=len(rows),
                max_abs_tensor_diff_kg_m2=max(errors), original_slot_fit_mm3=parts)


def vertices(m, d, name):
    g = m.geom(name + "_visual").id
    mesh = m.geom_dataid[g]
    i = m.mesh_vertadr[mesh]
    world = m.mesh_vert[i:i+m.mesh_vertnum[mesh]] @ d.geom_xmat[g].reshape(3, 3).T + d.geom_xpos[g]
    u = m.body("upper").id
    return 1000 * (world - d.xpos[u]) @ d.xmat[u].reshape(3, 3)


def verify(p, length, base):
    expected_hole = {290: 59, 300: 49, 310: 39, 320: 29}[length]
    assert inspect_layout(p).arm_mm == length
    with Session(p) as s:
        m, d = s.engine.model, s.engine.data
        assert m.nq == m.nu == 2
        u = m.body("upper").id
        elbow = 1000*d.xanchor[m.joint("J2").id]
        elbow_ref = np.add(base, [length*cos(radians(30)), length*.5, 151])
        np.testing.assert_allclose(elbow, elbow_ref, atol=1e-6)
        tip = np.array(s.pose()["pos"])*1000
        np.testing.assert_allclose(tip, elbow_ref + [250*cos(radians(125)), 250*sin(radians(125)), -31],
                                   atol=1e-6)
        rail = vertices(m, d, "L1_LCF6_2020_200")
        start = length - 270
        np.testing.assert_allclose([min(rail[:,0]), max(rail[:,0])], [start, start+200], atol=.0001)
        screw = vertices(m, d, "L1_setting_M3x16")
        x = float((max(screw[:,0])+min(screw[:,0]))/2)
        assert abs(x - 79) < .001 and abs(x - start - expected_hole) < .001
        for hole in (29, 39, 49, 59):
            dx = rail[:, 0] - start - hole
            mask = abs(dx) < 2
            assert mask.sum() > 50
            np.testing.assert_allclose(np.hypot(dx[mask], rail[mask, 1]), 1.7, atol=.001)
        for name, cx, half in (("upper_rail", start+100, 100), ("elbow_socket", length-56, 80),
                               ("shoulder_socket", 42.75, 65.25)):
            geom = m.geom(name)
            np.testing.assert_allclose([geom.pos[0]*1000, geom.size[0]*1000], [cx, half], atol=.00001)
        assert abs(m.body_mass[u] - .683447887384) < 1e-10
        forearm = m.body("forearm").id
        assert abs(m.body_mass[forearm] - .21365350132) < 1e-10
        s.set_target("J1", radians(55))
        s.wait(.20)
        reading = degrees(s.joints()["J1"]["value"])
        s.set_target("J2", radians(65))
        s.wait(.7)
        center = vertices(m, d, "J2_pinion_M3x6").mean(axis=0)
        radius = np.linalg.norm(center[:2] - [length-45, 0])
        assert 4 < radius < 6, radius
        return dict(L1_mm=length, hole_mm=expected_hole, rail_x_mm=[start,start+200], base_mm=base,
                    tcp_mm=tip.tolist(), upper_com_mm=(1000*m.body_ipos[u]).tolist(),
                    J1_after_200ms_deg=reading, J2_screw_radius_mm=float(radius))


def launch(p, folder, report):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
    from studio.recent_projects import RecentProjects
    from studio.ui import MainWindow
    app = W.QApplication.instance() or W.QApplication([])
    for font in ("msyh.ttc", "msyhbd.ttc", "consola.ttf"):
        G.QFontDatabase.addApplicationFont("C:/Windows/Fonts/" + font)
    app.setFont(G.QFont("Microsoft YaHei", 9))
    win = MainWindow(p, recent=RecentProjects(folder/"用户"/"recent.json"))
    win.show()
    dest = folder/"别处"/"320 mm 试排"
    dest.mkdir(parents=True)
    errors, result = [], dict(platform=app.platformName(), device_pixel_ratio=win.devicePixelRatioF())
    step = 0
    limit = monotonic() + 60

    def visit():
        nonlocal step
        dlg = app.activeModalWidget()
        try:
            assert dlg.objectName() == "v2LayoutDialog"
            assert monotonic() < limit, dlg.status.text()
            if dlg.job is not None:
                C.QTimer.singleShot(80, visit)
                return
            assert len(dlg.images) == 2, dlg.status.text()
            if step == 0:
                dlg.length.setCurrentIndex(dlg.length.findData(320))
                for field, pos in zip(dlg.coords, (25, -130, 5)):
                    field.setValue(pos)
                assert not dlg.save.isEnabled()
                dlg.refresh.click()
            elif step == 1:
                assert dlg.save.isEnabled() and dlg.reports[1]["length_mm"] == 320, dlg.status.text()
                result["comparison"] = dlg.reports
                assert dlg.images[0] != dlg.images[1]
                if report:
                    assert dlg.grab().save(str(report.with_suffix(".png")))
                from PySide6.QtTest import QTest
                QTest.mousePress(dlg.blink, C.Qt.LeftButton)
                assert dlg.views[1].pixmap().toImage() == dlg.views[0].pixmap().toImage()
                QTest.mouseRelease(dlg.blink, C.Qt.LeftButton)
                assert dlg.views[1].pixmap().toImage() != dlg.views[0].pixmap().toImage()
                normal = dlg.images[1]
                dlg.collision.click()
                assert normal != dlg.images[1]
                if report:
                    assert dlg.grab().save(str(report.with_name(report.stem+"-collision.png")))
                with patch.object(W.QFileDialog, "getExistingDirectory", return_value=str(dest)):
                    dlg.save.click()
            else:
                assert dlg.open_button.isVisible(), dlg.status.text()
                dlg.open_button.click()
                return
            step += 1
            C.QTimer.singleShot(90, visit)
        except BaseException as exc:
            errors.append(exc)
            if dlg:
                dlg.reject()

    try:
        C.QTimer.singleShot(80, visit)
        win.findChild(G.QAction, "action_v2_layout").trigger()
        if errors:
            raise errors[0]
        assert win.project.root == dest and inspect_layout(win.project).arm_mm == 320, win.console.toPlainText()
        assert (dest/"scripts"/"个人测试.py").read_bytes() == (p.root/"scripts"/"个人测试.py").read_bytes()
        np.testing.assert_allclose(np.array(win.session.pose()["pos"])*1000, result["comparison"][1]["endpoint_mm"])
        result["saved_and_opened"] = True
        return result
    finally:
        win.close()


def run(folder, report):
    p = copy_template(APP/"examples/V2_J1_J2", folder/"我的原工程")
    (p.root/"scripts/个人测试.py").write_text("print('保留')", encoding="utf8")
    p.data["scripts"].append("scripts/个人测试.py")
    p.save()
    original = file_map(p.root)
    base = (0., -150., 0.)
    tests = []
    previous = p
    for arm in (290, 300, 310, 320):
        previous = save_variant(previous, Layout(arm, base), folder/f"试排 {arm}")
        tests.append(verify(Project.open(previous.root), arm, base))
    assert all(a["J1_after_200ms_deg"] > b["J1_after_200ms_deg"] for a,b in zip(tests, tests[1:]))
    try:
        save_variant(p, Layout(290, base), previous.root)
    except ValueError:
        assert inspect_layout(Project.open(previous.root)).arm_mm == 320
    else:
        raise AssertionError("已有工程被覆盖")
    old = copy_template(APP/"examples/V2_J1_J2", folder/"旧版 300")
    robot = old.root/old.data["robot"]
    xml = ET.parse(robot)
    for owner in xml.iter():
        for child in list(owner):
            if "pinion_index" in child.get("name", ""):
                owner.remove(child)
    xml.write(robot, encoding="utf-8", xml_declaration=True)
    old.data.pop("transmission")
    old.save()
    variant = save_variant(old, Layout(310, (12., -137., 7.)), folder/"旧版 310")
    legacy = verify(variant, 310, (12., -137., 7.))
    assert "transmission" not in variant.data
    desktop = launch(p, folder, report)
    assert file_map(p.root) == original
    return dict(source_files_unchanged=len(original), variants=tests, legacy=legacy, ui=desktop)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, help="可选 Arm500_R2 设计目录，独立逐零件重算四档惯量")
    parser.add_argument("--report", type=Path, help="选填，输出 JSON 与同名窗口截图")
    args = parser.parse_args()
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="V2 孔位 ") as folder:
        report = run(Path(folder), args.report)
    report["ledger_verification"] = ledger_check(args.source) if args.source else None
    result = json.dumps(report, ensure_ascii=False, indent=2)
    if args.report:
        args.report.write_text(result+"\n", encoding="utf8")
    print(result)
