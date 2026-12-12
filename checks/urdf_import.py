"""从 URDF 源坐标独立计算末端，并通过桌面导入、动力学和迁移读取对照。"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import math
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET

import numpy as np
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from studio import robot
from studio.control import Session
from studio.project import Project
from studio.ui import MainWindow
from studio.urdf import ImportOptions


def turn(axis, angle):
    x,y,z = np.asarray(axis)/np.linalg.norm(axis)
    skew = np.array([[0,-z,y],[z,0,-x],[-y,x,0]])
    return np.eye(3) + np.sin(angle)*skew + (1-np.cos(angle))*skew@skew


def original_fk(source, tip, targets):
    ancestors = {j.find("child").get("link"): j for j in source.findall("joint")}
    chain = []
    while tip in ancestors:
        j = ancestors[tip]
        chain.append(j)
        tip = j.find("parent").get("link")
    pos, rotation = np.zeros(3), np.eye(3)
    for j in reversed(chain):
        node = j.find("origin")
        if node is not None:
            pos += rotation@np.fromstring(node.get("xyz","0 0 0"), sep=" ")
            r,p,y = np.fromstring(node.get("rpy","0 0 0"), sep=" ")
            rotation = rotation@turn([0,0,1],y)@turn([0,1,0],p)@turn([1,0,0],r)
        if j.get("type") == "fixed":
            continue
        mimic = j.find("mimic")
        value = (targets[mimic.get("joint")]*float(mimic.get("multiplier",1))+float(mimic.get("offset",0))
                 if mimic is not None else targets[j.get("name")])
        axis = j.find("axis")
        u = np.fromstring(axis.get("xyz"), sep=" ") if axis is not None else np.array([1.,0.,0.])
        if j.get("type") == "prismatic":
            pos += rotation@u*value
        else:
            rotation = rotation@turn(u,value)
    return pos, rotation


def compare(session, tree, link, inputs):
    # Project base is the identity transform in these fixtures.
    pos, R = original_fk(tree,link,inputs)
    actual = session.engine.forward(inputs)
    error = np.linalg.norm(pos-np.asarray(actual["pos"]))
    w,x,y,z = actual["quat"]
    real_R = np.array([[1-2*(y*y+z*z),2*(x*y-z*w),2*(x*z+y*w)],
                       [2*(x*y+z*w),1-2*(x*x+z*z),2*(y*z-x*w)],
                       [2*(x*z-y*w),2*(y*z+x*w),1-2*(x*x+y*y)]])
    rot = np.max(np.abs(R-real_R))
    assert error < 3e-6 and rot < 8e-6, (error,rot)
    return float(error),float(rot)


def desktop(folder):
    project = Project.create(folder/"desktop")
    project.data["scene"] = []
    project.save()
    win = MainWindow(project)
    win.show()
    QTest.qWait(60)
    path = ROOT/"assets/import/rotary_gripper.urdf"
    initial_digest = sha256(path.read_bytes()).hexdigest()
    def choose():
        d = W.QApplication.activeModalWidget()
        d.findChild(W.QComboBox,"urdfTip").setCurrentText("right_finger")
        d.accept()
    with patch.object(W.QFileDialog,"getOpenFileName",return_value=(str(path),"")):
        C.QTimer.singleShot(20,choose)
        win.findChild(G.QAction,"action_import_robot").trigger()
    assert set(win.session.joints()) == {"wrist","jaw","paired_jaw"}, win.console.toPlainText()
    p = win.project
    s = win.session
    assert s.joints()["paired_jaw"]["target"] is None
    xml = ET.fromstring(robot.read_robot(p))
    assert xml.find(".//body[@name='right_finger']/site").get("name") == "tip"
    assert math.isclose(float(xml.find("actuator/position[@joint='jaw']").get("user")), .05)
    assert all(x.get("group") == ("2" if "__visual_" in x.get("name") else "3")
               for x in xml.findall(".//geom"))
    q = {"wrist":.55,"jaw":.012}
    s.trajectory([(.9,q)])
    s.wait(.7)
    joints = s.joints()
    assert abs(joints["wrist"]["value"]-.55) < .005 and abs(joints["jaw"]["value"]-.012)<.0006, joints
    assert abs(joints["paired_jaw"]["value"]+joints["jaw"]["value"]) < .0001
    source = ET.parse(path).getroot()
    errors = [compare(s,source,"right_finger",{"wrist":a,"jaw":b}) for a,b in ((0,.001),(.8,.008),(-1.6,.016))]
    win._readouts(s.state())
    win._display()
    QTest.qWait(120)
    assert win.grab().save(str(ROOT/"evidence/urdf-import-window.png"))
    moved = p.save_as(folder/"moved")
    win.open_project(moved.root)
    assert compare(win.session,source,"right_finger",q)[0] < 3e-6
    assert sha256(path.read_bytes()).hexdigest() == initial_digest
    win.close()
    return dict(reference="independent URDF XYZ/RPY and axis chain", max_fk_m=max(a for a,b in errors),
                max_rotation_matrix_error=max(b for a,b in errors),
                settled={name:item["value"] for name,item in joints.items()}, migrated=True)


def resource_cases(folder):
    path = ROOT/"assets/import/rotary_gripper.urdf"
    package = folder/"demo_description"
    (package/"urdf").mkdir(parents=True)
    (package/"package.xml").write_text("<package><name>demo_description</name></package>",encoding="utf8")
    tree = ET.parse(path)
    geom = tree.find("link[@name='base']/visual/geometry")
    geom.clear()
    obj = ROOT/"examples/Arm500_R2/robot/meshes/A00_5mm_riser.stl"
    for k in (1,2):
        dest = package/f"part{k}"/"same.stl"
        dest.parent.mkdir()
        dest.write_bytes(obj.read_bytes())
        if k == 2:
            vis = ET.SubElement(tree.find("link[@name='base']"),"visual")
            geom = ET.SubElement(vis,"geometry")
        ET.SubElement(geom,"mesh",filename=f"package://demo_description/part{k}/same.stl",
                      scale=f".00{k} .00{k} .00{k}")
    candidate = package/"urdf"/"source.urdf"
    tree.write(candidate,encoding="utf-8")
    p = Project.create(folder/"resource-import")
    options = ImportOptions(continuous={"wrist":(-3.,3.)})
    robot.import_robot(p,candidate,options)
    p.save()
    xml = ET.fromstring(robot.read_robot(p))
    assert len(xml.findall("asset/mesh")) == 2
    assert all(not Path(m.get("file")).is_absolute() for m in xml.findall("asset/mesh"))
    package.rename(folder/"relocated_source")
    Session(Project.open(p.root)).close()
    bad = folder/"broken.urdf"
    tree.write(bad,encoding="utf-8")
    before = p.data["robot"]
    for broken, opts, reason in ((bad,options,"ROS 包"),(path,None,"工作窗")):
        try:
            robot.import_robot(p,broken,opts)
        except ValueError as exc:
            assert reason in str(exc), exc
        else:
            raise AssertionError("unexpected import")
        assert p.data["robot"] == before
    return dict(same_basename_two_scales=True, runs_without_original_package=True,
                missing_package_and_unset_continuous_preserve_model=True)


REVISION = "d3afe76132fc76b0f9b2359cbaef47a3766e7fbb"


def kuka_project(folder):
    base = f"https://raw.githubusercontent.com/bulletphysics/bullet3/{REVISION}/data/kuka_iiwa/"
    bundle = folder/"kuka"
    bundle.mkdir()
    def fetch(name):
        dst = bundle/name
        dst.parent.mkdir(parents=True, exist_ok=True)
        cdn = f"https://cdn.jsdelivr.net/gh/bulletphysics/bullet3@{REVISION}/data/kuka_iiwa/"
        api = "https://api.github.com/repos/bulletphysics/bullet3/contents/data/kuka_iiwa/"
        try:
            with urlopen(cdn+name, timeout=15) as response:
                raw = response.read()
        except OSError:
            request = Request(api+name+"?ref="+REVISION, headers={"Accept":"application/vnd.github.raw+json",
                                                                 "User-Agent":"ArmStudio-model-check"})
            with urlopen(request, timeout=30) as response:
                raw = response.read()
        dst.write_bytes(raw)
        return dst
    path = fetch("model.urdf")
    tree = ET.parse(path).getroot()
    filenames = sorted({n.get("filename") for n in tree.findall(".//mesh")})
    with ThreadPoolExecutor(max_workers=5) as pool:
        files = list(pool.map(fetch,filenames))
    p = Project.create(folder/"seven-axis")
    p.data["scene"] = []
    robot.import_robot(p,path,ImportOptions(hinge_kp=900))
    p.save()
    return p,tree,base,path,files


def kuka(folder):
    p,tree,base,path,files=kuka_project(folder)
    s = Session(p)
    try:
        q = dict(zip(s.joints(),(.4,-.32,.2,-.45,.35,.3,-.55),strict=True))
        errors = [compare(s,tree,"lbr_iiwa_link_7",{n:scale*v for n,v in q.items()}) for scale in (-1.,0.,1.)]
        s.trajectory([(2.4,q)])
        s.wait(1.)
        joints = s.joints()
        residual = max(abs(joints[n]["value"]-v) for n,v in q.items())
        assert residual < .055, residual
        from p0 import save_png
        rgb = s.engine.render(700,520,122,-17,2.35,[0,0,.61])
        save_png(ROOT/"evidence/urdf-seven-axis.png",rgb)
        return dict(source=base+"model.urdf", urdf_sha256=sha256(path.read_bytes()).hexdigest(),
                    original_meshes=len(files), independent_axes=len(q), max_fk_m=max(a for a,b in errors),
                    max_rotation_matrix_error=max(b for a,b in errors), tracking_error_rad=residual)
    finally:
        s.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--kuka", action="store_true", help="从固定版本下载公开 KUKA iiwa 描述及 16 个网格到临时目录")
    args = parser.parse_args()
    app = W.QApplication([])
    with TemporaryDirectory(prefix="armstudio-urdf-") as tmp:
        root = Path(tmp)
        report = dict(desktop=desktop(root), packages=resource_cases(root))
        if args.kuka:
            real = kuka(root)
            (ROOT/"evidence/urdf-seven-axis.json").write_text(json.dumps(real,indent=2)+"\n",encoding="utf8")
            print(real)
    text = json.dumps(report,ensure_ascii=False,indent=2)
    (ROOT/"evidence/urdf-import.json").write_text(text+"\n",encoding="utf8")
    print(text)
