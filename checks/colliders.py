"""独立碰撞几何的桌面编辑、精确 AABB/惯量与双指加载验证。"""
import json
from math import acos, atan2, pi
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import mujoco as mj
import numpy as np
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from studio import robot
from studio.colliders import CollisionDraft, mesh_box
from studio.control import Session
from studio.project import Project
from studio.ui import MainWindow
from studio.workbench_colliders import ColliderDialog, ShapeDialog


def ordinary(folder):
    p = Project.open(ROOT/"examples/bench").save_as(folder/"普通 分件")
    raw = folder/"分件.obj"
    raw.write_text("v 0 0 0\nv 1 0 0\nv 0 2 0\nv 0 0 3\nf 1 3 2\nf 1 2 4\nf 1 4 3\nf 2 3 4\n", encoding="ascii")
    robot.import_mesh(p, raw, "upper", "cm", (.023,.016,.052), (0,0,pi/2))
    # 让该活动连杆的质量由原始几何求和，并保留外部编辑器的元数据与文档注释。
    src = robot.read_robot(p)
    from xml.dom import minidom
    doc = minidom.parseString(src)
    link = next(b for b in doc.getElementsByTagName("body") if b.getAttribute("name")=="upper")
    link.removeChild(link.getElementsByTagName("inertial")[0])
    custom = doc.createElement("custom")
    text = doc.createElement("text")
    text.setAttribute("name","foreign_label")
    text.setAttribute("data","保留")
    custom.appendChild(text)
    doc.documentElement.appendChild(custom)
    doc.insertBefore(doc.createProcessingInstruction("cad","example"),doc.documentElement)
    doc.documentElement.appendChild(doc.createComment("分件备注"))
    robot.store_xml(p,doc.toxml(encoding="utf-8"),p.data["tip"])
    p.save()
    host = MainWindow(p)
    host.show()
    try:
        m = host.session.engine.model
        before = tuple(getattr(m,attr).copy() for attr in ("body_mass","body_ipos","body_iquat","body_inertia"))
        g = m.geom("分件_visual").id
        center,extents = mesh_box(m, "upper", g)
        assert np.allclose(center,[.013,.021,.067],atol=1e-8) and np.allclose(extents,[.02,.01,.03],atol=1e-8)
        host.select_node("link","upper")
        outcomes = []
        def open_editor():
            dialog = W.QApplication.activeModalWidget()
            try:
                assert isinstance(dialog,ColliderDialog)
                assert dialog.link.currentText()=="upper"
                def fit_box():
                    form = W.QApplication.activeModalWidget()
                    try:
                        assert isinstance(form,ShapeDialog)
                        form.fit_button.click()
                        form.name.setText("分件碰撞")
                        form.buttons.button(W.QDialogButtonBox.Ok).click()
                    except BaseException as exc:
                        outcomes.append(exc)
                        form.reject()
                C.QTimer.singleShot(35,fit_box)
                dialog.add.click()
                assert dialog.edit.isEnabled()
                dialog.save.click()
                assert dialog.result()==W.QDialog.Accepted,dialog.message.text()
                outcomes.append(True)
            except BaseException as exc:
                outcomes.append(exc)
                if dialog: dialog.reject()
        C.QTimer.singleShot(80,open_editor)
        host.findChild(G.QAction, "action_colliders").trigger()
        assert outcomes==[True],outcomes
        assert host.overlays[0].isChecked()
        project = Project.open(p.root)
        stored = robot.read_robot(project)
        assert "<?cad example?>" in stored and "<!--分件备注-->" in stored and 'data="保留"' in stored
        foreign = minidom.parseString(stored)
        for node in foreign.getElementsByTagName("text")+foreign.getElementsByTagName("geom"):
            if node.getAttribute("name") in {"分件碰撞","armstudio_collider_editor_v1"}:
                node.parentNode.removeChild(node)
        assert foreign.toxml() == doc.toxml()
        m = host.session.engine.model
        assert all(np.array_equal(a,getattr(m,s)) for a,s in zip(before,("body_mass","body_ipos","body_iquat","body_inertia")))
        managed = m.geom("分件碰撞").id
        assert m.geom_group[managed]==3 and int(m.geom_contype[g])==0 and int(m.geom_conaffinity[g])==0
        assert np.allclose(m.geom_size[managed],extents/2)
        d = CollisionDraft(project)
        assert d.editable("upper","分件碰撞") and not d.editable("upper","upper_beam")
        external = CollisionDraft(project)
        altered = next(g for g in external.geoms("upper") if g.getAttribute("name")=="分件碰撞")
        altered.setAttribute("mass",".019")
        assert not external.editable("upper","分件碰撞")
        original = Path(project.root)/project.data["robot"]
        try:
            d.remove("upper","upper_beam")
            raise AssertionError("外部几何被移除")
        except ValueError:
            pass
        for kind, dims in (("sphere",[.006]),("capsule",[.003,.008]),("cylinder",[.005,.014])):
            d.put("upper","分件碰撞",kind,[.1,.03,.02],[.25,-.3,.48],dims,original="分件碰撞")
            host._change(d.apply)
            project = Project.open(p.root)
            m = host.session.engine.model
            ge = m.geom("分件碰撞")
            expected = dims if kind=="sphere" else [dims[0],dims[1]/2]
            assert np.allclose(ge.size[:len(dims)],expected)
            quat = np.empty(4)
            mj.mju_euler2Quat(quat,np.array([.25,-.3,.48]),"xyz")
            assert np.allclose(ge.quat,quat)
            d = CollisionDraft(project)
        # 外部 XML 已显式引用此几何，模型编辑器不能替用户删除该约束。
        before_pair = Path(project.root,project.data["robot"]).read_bytes()
        pair = b'<pair geom1="foot" geom2="'+"分件碰撞".encode("utf8")+b'"/>'
        host._change(lambda p: robot.store_xml(p,before_pair.replace(b"</contact>",pair+b"</contact>"),p.data["tip"]))
        blocked = ColliderDialog(host)
        blocked.link.setCurrentText("upper")
        blocked.refresh("分件碰撞")
        blocked.delete.click()
        manifest = (project.root/"project.json").read_bytes()
        old = host.session
        blocked.save.click()
        assert "保存失败" in blocked.message.text() and "分件碰撞" in blocked.message.text()
        assert host.session is old and (project.root/"project.json").read_bytes()==manifest
        blocked.reject()
        host._change(lambda p: robot.store_xml(p,before_pair,p.data["tip"]))
        d.remove("upper","分件碰撞")
        host._change(d.apply)
        assert original.exists() and "分件碰撞" not in CollisionDraft(Project.open(p.root)).owned
        return dict(local_center_mm=(center*1000).tolist(),local_extents_mm=(extents*1000).tolist(),
                    source_xml_preserved=True,auto_mass_kg=before[0][m.body("upper").id],
                    all_inertial_arrays_identical=True,gui_collision_overlay=True,
                    edited_forms=["box","sphere","capsule","cylinder"],invalid_commit_rolled_back=True)
    finally:
        host.close()


def pose(x,y):
    angle = acos((x*x+(y+.15)**2-.18)/.18)
    shoulder = atan2(y+.15,x)-angle/2
    return dict(J1=shoulder,J2=angle,J3=-shoulder-angle)


def jaw_test(folder):
    project = Project.open(ROOT/"examples/Arm500_R2").save_as(folder/"R2 双指")
    def trial(project,names,picture=False):
        with Session(project) as arm:
            m,d = arm.engine.model,arm.engine.data
            left,right = [m.geom(name).id for name in names]
            def opening():
                axis = d.geom_xmat[right].reshape(3,3)[:,0]
                return 1000*(np.dot(d.geom_xpos[right]-d.geom_xpos[left],axis) - m.geom_size[right,0] - m.geom_size[left,0])
            arm.wait(.20)
            x,y = arm.state()["objects"]["cube"][:2]
            unloaded = opening()
            arm.trajectory([(.85,dict(pose(x,y+.072),jaw=.008))])
            arm.trajectory([(1.25,pose(x,y))])
            arm.wait(.30)
            arm.trajectory([(.50,{"jaw":0})])
            arm.wait(.40)
            forces, gap = [], []
            for _ in range(250):
                arm.step()
                forces.append([sum(c["normal_force_n"] or 0 for c in arm.contacts() if {c["a"],c["b"]}=={"cube",n}) for n in names])
                gap.append(opening())
            # 将实际几何开口与独立碰撞求解穿入量对照。软接触受载后允许穿入。
            cube = m.geom("cube").id
            axis = d.geom_xmat[right].reshape(3,3)[:,0]
            projected_width = 2000*np.dot(np.abs(d.geom_xmat[cube].reshape(3,3).T @ axis),m.geom_size[cube])
            depth = [-1000*min(c["distance"] for c in arm.contacts() if {c["a"],c["b"]}=={"cube",n}) for n in names]
            assert np.min(forces)>.05 and max(gap)-min(gap)<.02
            assert abs(projected_width-gap[-1]-sum(depth))<.1,(projected_width,gap[-1],depth)
            if picture:
                ims = []
                for collision in [False,True]:
                    pixels = arm.engine.render(480,325,90,-13,.205,[x,y,.037],collision=collision,axes=False,trail=False)
                    ims.append(G.QImage(pixels.data,480,325,pixels.strides[0],G.QImage.Format_RGB888).copy())
                sheet = G.QImage(960,355,G.QImage.Format_RGB888)
                sheet.fill(G.QColor("#edf3f3"))
                painter = G.QPainter(sheet)
                painter.setFont(G.QFont("Microsoft YaHei UI", 10))
                for i,(img,text) in enumerate(zip(ims,["R2 外观","碰撞层 · 左右独立指垫"])):
                    painter.drawImage(i*480,0,img)
                    painter.drawText(i*480+12,346,text)
                painter.end()
                assert sheet.save(str(ROOT/"evidence/edited-colliders.png"))
            return dict(open_mm=unloaded,closed_on_cube_mm=[min(gap),max(gap)],
                        projected_cube_width_mm=projected_width,deepest_pad_contact_mm=depth,
                        min_pad_force_n=np.min(forces,axis=0).tolist(),both_loaded_steps=len(gap),
                        slide_feedback_mm=1000*arm.joints()["jaw"]["value"])
    stock = trial(project,["left_pad","right_pad"])
    draft = CollisionDraft(project)
    names = []
    for link,sign in (("left",1),("right",-1)):
        name = link+"_liner"
        draft.put(link,name,"box",[sign*.004,0,0],[0,0,0],[.001,.02,.016])
        names.append(name)
    draft.apply(project)
    project.save()
    modified = trial(Project.open(project.root),names,True)
    assert np.isclose(stock["open_mm"]-modified["open_mm"],2,atol=.01)
    assert modified["slide_feedback_mm"]>stock["slide_feedback_mm"]+.8
    return dict(stock=stock,with_two_1mm_liners=modified)


if __name__=="__main__":
    app=W.QApplication([])
    if app.platformName()=="offscreen" and not G.QFontDatabase.families():
        G.QFontDatabase.addApplicationFont(str(Path(os.environ["WINDIR"])/"Fonts/msyh.ttc"))
    with TemporaryDirectory() as temp:
        result=dict(ordinary=ordinary(Path(temp)),r2=jaw_test(Path(temp)))
    out=json.dumps(result,indent=2,ensure_ascii=False)
    (ROOT/"evidence/edited-colliders.json").write_text(out+"\n",encoding="utf8")
    print(out)
