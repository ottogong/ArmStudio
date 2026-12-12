"""Batch real V1 CAD facets through UI, then compare independent frozen poses and migrated undo."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import sys
import xml.etree.ElementTree as ET

import mujoco as mj
import numpy as np
from PySide6 import QtGui as G,QtWidgets as W

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio import robot
from studio.cad_parts import AssemblyPose,BatchPreview,HISTORY,undo
from studio.control import Session
from studio.project import Project
from studio.ui import MainWindow

PARTS=["s2_377ec0","s2_4c9896","s2_528fa7"]


def verts(engine,name):
    m,d=engine.model,engine.data
    g=m.geom(name).id
    k=m.geom_dataid[g]
    a=m.mesh_vertadr[k]
    return m.mesh_vert[a:a+m.mesh_vertnum[k]]@d.geom_xmat[g].reshape(3,3).T+d.geom_xpos[g]


def sampled_error(a,b):
    def nearest(x,y):
        samples=x[np.linspace(0,len(x)-1,min(128,len(x)),dtype=int)]
        return max(np.min(np.linalg.norm(y-v,axis=1)) for v in samples)
    return float(max(nearest(a,b),nearest(b,a))*1000)


def export_yup_mm(path,out,r,p,off):
    src=path.read_bytes()
    count=int.from_bytes(src[80:84],"little")
    assert len(src)==84+count*50
    fs=np.frombuffer(src[84:],dtype=[("n","<f4",3),("v","<f4",(3,3)),("tag","<u2")]).copy()
    world=fs['v']@r.T+p
    # Independently invert Xworld=Xcad, Yworld=-Zcad, Zworld=Ycad; STL stores vertex units in mm.
    rel=(world-off)*1000
    fs['v']=np.stack((rel[...,0],rel[...,2],-rel[...,1]),axis=-1)
    norm=fs['n']@r.T
    fs['n']=np.column_stack((norm[:,0],norm[:,2],-norm[:,1]))
    out.write_bytes(src[:84]+fs.tobytes())


def fail(fn,word):
    try:
        fn()
    except (ValueError,OSError) as exc:
        assert word in str(exc),str(exc)
        return
    raise AssertionError(word)


def workflow(tmp):
    original=Project.open(ROOT/"examples/V1_B125")
    p=original.save_as(tmp/"一代 非零姿态")
    p.data["base"]={"pos":[.083,-.026,.17],"euler":[.16,-.11,.33]}
    xml=ET.fromstring(robot.read_robot(p))
    xml.find(".//joint[@name='J2']").set("ref",".17")
    robot.apply_robot(p,ET.tostring(xml,encoding="unicode"))
    p.save()
    host=MainWindow(p)
    host.physics_timer.stop()
    host.display_timer.stop()
    s=host.session
    s.set_target("J1",.41)
    s.set_target("J2",-.62)
    s.wait(1.3)
    s.pause()
    at={n:j['value'] for n,j in s.joints().items()}
    assert abs(at['J1']-.41)<.03 and abs(at['J2']+.62)<.03,at
    parent_q=s.engine.data.qpos.copy()
    time=s.clock
    source=s.engine.model.body("tool_link").id
    dest=s.engine.model.body("first_link").id
    off=np.array([.035,-.019,.124])
    paths=[]
    for name in PARTS:
        out=tmp/(name+".stl")
        export_yup_mm(p.root/"robot/meshes"/(name+".stl"),out,s.engine.data.xmat[source].reshape(3,3),s.engine.data.xpos[source],off)
        paths.append(out)
    initial={name:verts(s.engine,name) for name in PARTS}
    local_check=BatchPreview(AssemblyPose(s),[p.root/"robot/meshes"/(n+".stl") for n in PARTS],
                             "tool_link","first_link","m")
    try:
        local_error=max(sampled_error(initial[n],verts(local_check.session.engine,g)) for n,g in zip(PARTS,local_check.geoms))
        assert local_error<.0001,local_error
    finally:
        local_check.close()
    before=p.data["robot"]
    # The original one-file form's zero local transform leaves even a metre-based source at the wrong link.
    old=p.save_as(tmp/"单件对照")
    robot.import_mesh(old,old.root/"robot/meshes/s2_4c9896.stl","first_link","m")
    with Session(old) as single:
        e=single.engine
        e.data.qpos[:]=parent_q
        mj.mj_forward(e.model,e.data)
        i=e.model.geom("s2_4c9896").id
        j=e.model.geom("s2_4c9896_2_visual").id
        baseline=float(np.linalg.norm(e.data.geom_xpos[i]-e.data.geom_xpos[j])*1000)
        assert baseline>80
    host.findChild(G.QAction,"action_cad_parts").trigger()
    dlg=host.workbenches["cad_parts"]
    dlg.set_paths(paths)
    dlg.source.setCurrentIndex(dlg.source.findData(None))
    dlg.target.setCurrentText("first_link")
    dlg.orientation.setCurrentIndex(dlg.orientation.findData("y_up"))
    for box,value in zip(dlg.offset,off*1000):box.setValue(value)
    dlg.build.click()
    proposal=dlg.preview
    assert proposal and len(proposal.geoms)==3,dlg.note.text()
    preview=proposal.session.engine
    names=proposal.geoms.copy()
    errors={n:sampled_error(initial[n],verts(preview,g)) for n,g in zip(PARTS,names)}
    assert max(errors.values())<.0001,errors
    assert all(preview.model.geom_bodyid[preview.model.geom(n).id]==dest for n in names)
    approx=np.array(proposal.bounds()[1])*1000
    np.testing.assert_allclose(approx,np.ptp(np.vstack(list(initial.values())),axis=0)*1000,atol=.0001)
    dlg.only.setChecked(True)
    dlg.joint.setCurrentText("J2")
    dlg.value.setValue(30.)
    parent_static=max(sampled_error(initial[n],verts(preview,g)) for n,g in zip(PARTS,names))
    child_motion=max(sampled_error(initial[n],verts(preview,n)) for n in PARTS)
    assert parent_static<.0001 and child_motion>6,(parent_static,child_motion)
    dlg.joint.setCurrentText("J1")
    dlg.value.setValue(65.)
    transport=max(sampled_error(initial[n],verts(preview,g)) for n,g in zip(PARTS,names))
    assert transport>10 and s.clock==time and np.array_equal(s.engine.data.qpos,parent_q)
    dlg.value.setValue(np.degrees(at['J1']))
    W.QApplication.processEvents()
    assert dlg.grab().save(str(ROOT/"evidence/cad-parts-window.png"))
    # A bad second mesh cannot modify the project or replace the accepted preview's bytes.
    bad=tmp/"bad.obj";bad.write_text("not a surface\n",encoding="ascii")
    fail(lambda:BatchPreview(dlg.pose,[paths[0],bad],None,"first_link","mm"),"")
    assert Project.open(p.root).data["robot"]==before
    for path in paths:path.unlink()  # user-selected sources are now unavailable
    dlg.apply.click()
    assert host.session.clock==0 and dlg.back.isEnabled() and host.project.data["robot"]!=before,dlg.note.text()
    installed=host.project
    row=installed.data[HISTORY][-1]
    assert row['import']['axes']=='y_up' and row['import']['source_frame'] is None
    host.save_as(tmp/"迁移 副本")
    copy=host.project
    assert copy.root!=p.root and host.session.clock==0
    assert all(not path.is_absolute() and (copy.root/path).is_file() for path in (Path(row['before']),Path(row['after'])))
    m=host.session.engine.model
    for name in names:
        g=m.geom(name).id
        assert m.geom_contype[g]==m.geom_conaffinity[g]==0
    host.session.engine.data.qpos[:]=parent_q
    mj.mj_forward(m,host.session.engine.data)
    migrated=max(sampled_error(initial[n],verts(host.session.engine,g)) for n,g in zip(PARTS,names))
    assert migrated<.0001
    host.findChild(G.QAction,"action_cad_parts").trigger()
    dlg=host.workbenches['cad_parts']
    dlg.back.click()
    assert host.project.data['robot']==before and HISTORY not in host.project.data and not dlg.back.isEnabled()
    assert all(host.session.engine.model.geom(n).id>=0 for n in PARTS)
    assert installed.data['robot']==row['after'] and Project.open(p.root).data['robot']==row['after']
    host.close()
    return dict(meshes=PARTS,initial_hinge_rad=at,j2_reference_rad=.17,base=p.data['base'],frozen_s=time,
                legacy_zero_local_geo_center_error_mm=baseline,point_set_error_mm=errors,body_to_parent_error_mm=local_error,
                preview_bounds_mm=approx.tolist(),
                moved_original_with_J2_mm=child_motion,moved_imported_with_J2_mm=parent_static,
                moved_imported_with_J1_mm=transport,independent_preview=True,selected_sources_removed_before_apply=True,
                invalid_batch_preserves_manifest=True,migrated_vertex_error_mm=migrated,undo_survives_migration=True)


def slider_obj(tmp):
    p=Project.create(tmp/"直线轴 OBJ")
    robot.add_link(p,"carrier","base","slide",pos=(.03,.02,.10),axis=(1,0,0),limits=(-.07,.07),ref=.015)
    robot.add_link(p,"bracket","carrier","fixed",pos=(.02,-.013,.021))
    xml=ET.fromstring(robot.read_robot(p))
    xml.find("compiler").set("meshdir","parts/models")
    robot.apply_robot(p,ET.tostring(xml,encoding="unicode"))
    p.save()
    tetra=tmp/"工装.obj"
    tetra.write_text("v 0 0 0\nv 1 0 0\nv 0 2 0\nv 0 0 3\nf 1 3 2\nf 1 2 4\nf 2 3 4\nf 3 1 4\n",encoding="ascii")
    with Session(p) as s:
        n=next(iter(s.joints()))
        s.set_target(n,.046)
        s.wait(.6)
        pose=AssemblyPose(s)
        cand=BatchPreview(pose,[tetra],"bracket","bracket","cm")
        try:
            _,size=cand.bounds()
            np.testing.assert_allclose(size,[.01,.02,.03],atol=1e-7)
            baseline=verts(cand.session.engine,cand.geoms[0])
            q=s.joints()[n]['value']
            cand.apply_pose(n,q-.02)
            after=verts(cand.session.engine,cand.geoms[0])
            np.testing.assert_allclose(after-baseline,np.tile([-.02,0.,0.],(len(after),1)),atol=1e-8)
            cand.install(p)
            p.save()
        finally:
            cand.close()
    with Session(Project.open(p.root)) as reopened:
        np.testing.assert_allclose(np.ptp(verts(reopened.engine,"工装_visual"),axis=0),size,atol=1e-7)
    return dict(obj_in_cm_extent_mm=[round(v*1000,5) for v in size],fixed_body_follows_slide_mm=-20.,
                compiler_meshdir="parts/models",nonzero_slide_ref_m=.015)


if __name__=="__main__":
    app=W.QApplication([])
    if app.platformName()=="offscreen" and not G.QFontDatabase.families():
        fonts=Path(os.environ.get("WINDIR","C:/Windows"))/"Fonts/msyh.ttc"
        fid=G.QFontDatabase.addApplicationFont(str(fonts))
        if fid>=0:
            app.setFont(G.QFont(G.QFontDatabase.applicationFontFamilies(fid)[0],9))
    with TemporaryDirectory(prefix="armstudio-v1-cad-") as tmp:
        report=workflow(Path(tmp))
        report["other_joint_types"]=slider_obj(Path(tmp))
    (ROOT/"evidence/cad-parts.json").write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf8")
    print(json.dumps(report,ensure_ascii=False))
