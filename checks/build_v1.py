"""Build the V1/B125 from its final STEP and corroborate movable groups with the original preview."""
import argparse
import base64
from collections import Counter,defaultdict
import gzip
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import sys
import xml.etree.ElementTree as ET

import cv2
import numpy as np

APP=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(APP))
from studio.project import Project
from studio.scene import make_object
from build_r2 import write_stl

CAD_TO_WORLD=np.array([[1.,0,0],[0,0,-1],[0,1,0]])
STAGES=["mount","first_link","tool_link"]
H=62.5


def opt():
    tmp=Path(os.environ.get("TEMP","."))
    arg=argparse.ArgumentParser(description=__doc__)
    arg.add_argument("--step",type=Path,default=APP.parent/"二轴机械臂_整机_微张夹爪_B125_下挂座53.5mm.step")
    arg.add_argument("--preview",type=Path,default=APP.parent/"可动总装_至L座53.5/双轴可动预览.html")
    arg.add_argument("--survey",type=Path,default=tmp/"j2_large_mount_1202/survey.json")
    arg.add_argument("--ocp-dir",type=Path,default=tmp/"armC_ocp_20261202")
    arg.add_argument("--dest",type=Path,default=APP/"examples/V1_B125")
    arg.add_argument("--report",type=Path,default=APP/"evidence/v1-cad.json")
    return arg.parse_args()


def preview_stages(path):
    html=path.read_text("utf8")
    assert "vec3 j=vec3(-100.,0.,0.)" in html and "c*p.x+s*p.z,p.y,-s*p.x+c*p.z" in html
    raw=gzip.decompress(base64.b64decode(re.search(r'id="mesh">([^<]+)',html).group(1)))
    dt=np.dtype([("p","<i2",3),("normal","i1",3),("rgb","u1",3),("stage","u1"),("padding","u1")])
    vertices=np.frombuffer(raw,dt)
    clouds=[]
    for stage in range(3):
        samples=vertices[vertices["stage"]==stage]
        p,idx=np.unique(samples["p"],axis=0,return_index=True)
        pts=np.ascontiguousarray(p.astype("f4")*.025)
        tree=cv2.flann_Index(pts,dict(algorithm=1,trees=3))
        clouds.append((tree,samples["rgb"][idx],pts))
    return clouds,dict(Counter(map(int,vertices["stage"])))


def match_preview(points,clouds):
    sample=np.ascontiguousarray(np.unique(points.astype("f4").reshape(-1,3),axis=0))
    if len(sample)>450:sample=sample[np.linspace(0,len(sample)-1,450,dtype=int)]
    scores,colors=[],[]
    for tree,rgb,_ in clouds:
        idx,d=tree.knnSearch(sample,1,params={"checks":64})
        scores.append(round(float(np.median(np.sqrt(d))),4))
        values,counts=np.unique(rgb[idx.ravel()],axis=0,return_counts=True)
        colors.append(tuple(map(int,values[counts.argmax()])))
    return scores,colors


def extract(step,clouds):
    from OCP.STEPCAFControl import STEPCAFControl_Reader
    from OCP.TDocStd import TDocStd_Document
    from OCP.TCollection import TCollection_ExtendedString
    from OCP.XCAFDoc import XCAFDoc_DocumentTool,XCAFDoc_ColorTool,XCAFDoc_ColorGen,XCAFDoc_ColorSurf
    from OCP.Quantity import Quantity_Color,Quantity_TOC_sRGB
    from OCP.TDF import TDF_Label
    try:
        from OCP.TDF import TDF_LabelSequence as Seq
    except ImportError:
        from OCP.collections import Sequence_TDF_Label as Seq
    from OCP.TDataStd import TDataStd_Name
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.BRepMesh import BRepMesh_IncrementalMesh
    from OCP.TopAbs import TopAbs_FACE,TopAbs_REVERSED,TopAbs_SOLID
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS
    from OCP.TopLoc import TopLoc_Location
    from OCP.BRep import BRep_Tool
    as_face=TopoDS.Face_s if hasattr(TopoDS,"Face_s") else TopoDS.Face

    r=STEPCAFControl_Reader()
    r.SetNameMode(True);r.SetColorMode(True)
    if r.ReadFile(str(step))!=IFSelect_RetDone:raise ValueError("无法读取 STEP")
    doc=TDocStd_Document(TCollection_ExtendedString("XCAF"))
    if not r.Transfer(doc):raise ValueError("STEP 装配读取失败")
    st=XCAFDoc_DocumentTool.ShapeTool_s(doc.Main())
    colors=XCAFDoc_DocumentTool.ColorTool_s(doc.Main())
    def children(label):
        seq=Seq();st.GetComponents_s(label,seq)
        return [seq.Value(i) for i in range(1,seq.Length()+1)]
    def ref(label):
        out=TDF_Label()
        return out if st.GetReferredShape_s(label,out) else label
    def name(label):
        a=TDataStd_Name()
        return a.Get().ToExtString() if label.FindAttribute(TDataStd_Name.GetID_s(),a) else ""
    def color(label,shape):
        c=Quantity_Color()
        face=TopExp_Explorer(shape,TopAbs_FACE)
        for kind in (XCAFDoc_ColorGen,XCAFDoc_ColorSurf):
            if (XCAFDoc_ColorTool.GetColor_s(label,kind,c) or colors.GetColor(shape,kind,c)
                    or face.More() and colors.GetColor(face.Current(),kind,c)):
                return tuple(round(v*255) for v in c.Values(Quantity_TOC_sRGB))
        return None
    def faces(shape):
        solids=TopExp_Explorer(shape,TopAbs_SOLID)
        assert solids.More()
        solids.Next()
        assert not solids.More()
        BRepMesh_IncrementalMesh(shape,.20,False,.32,False)
        scan=TopExp_Explorer(shape,TopAbs_FACE)
        parts=[]
        while scan.More():
            face=as_face(scan.Current());loc=TopLoc_Location()
            mesh=BRep_Tool.Triangulation_s(face,loc)
            if mesh is not None:
                xf=loc.Transformation()
                vertices=np.array([mesh.Node(i).Transformed(xf).Coord() for i in range(1,mesh.NbNodes()+1)])
                ids=np.array([mesh.Triangle(i).Get() for i in range(1,mesh.NbTriangles()+1)])-1
                if face.Orientation()==TopAbs_REVERSED:ids=ids[:,[0,2,1]]
                parts.append(vertices[ids])
            scan.Next()
        return np.concatenate(parts)
    seq=Seq();st.GetFreeShapes(seq)
    assert seq.Length()==1
    labels=children(seq.Value(1))
    counts=[len(children(ref(g))) for g in labels]
    assert counts==[43,51,14,17,45],counts
    leaves=[]
    for group,g in enumerate(labels):
        for index,occ in enumerate(children(ref(g))):
            label=ref(occ)
            shape=st.GetShape_s(occ)
            tri=faces(shape)
            scores,colors_from_preview=match_preview(tri,clouds)
            stage=int(np.argmin(scores)) if scores is not None else [0,None,1,1,2][group]
            if group==1:
                if stage==2 or scores[stage]>.65 or sorted(scores)[1]-scores[stage]<2.:
                    raise ValueError(f"原预览无法佐证 {name(label)} 动组：{scores}")
            if (group,index) not in ((4,42),(4,43),(4,44)) and scores[stage]>min(scores)+1:
                raise ValueError(f"STEP 与预览动组不匹配：{group} / {index} / {name(label)} / {scores}")
            addition={"夹爪掌部":(0x69,0x84,0x90),"微张夹爪 左爪":(0x52,0x8f,0xa7),"微张夹爪 右爪":(0x52,0x8f,0xa7)}
            rgb=color(label,shape) or addition.get(name(label),colors_from_preview[stage])
            leaves.append((group,index,name(label),stage,rgb,tri,scores))
    return leaves


def vec(x):
    return " ".join(f"{float(v):.10g}" for v in x)


def build(args):
    template=APP/"examples/V1_B125"
    if args.dest.resolve()!=template.resolve() and args.dest.exists() and any(args.dest.iterdir()):
        raise ValueError("重建副本请选择空目录；随附 V1 示例仅在其自身目录更新")
    if args.ocp_dir.is_dir():sys.path.insert(0,str(args.ocp_dir))
    clouds,vertex_counts=preview_stages(args.preview)
    leaves=extract(args.step,clouds)
    frame=np.array(json.loads(args.survey.read_text("utf-8-sig"))["frame"]).reshape(4,4)
    frame[:3,3]*=10     # Survey occurrence translations are Fusion cm; the STEP B-reps use mm.
    inv=np.linalg.inv(frame)
    def local(points):return points@inv[:3,:3].T+inv[:3,3]
    def cad(points):return points@frame[:3,:3].T+frame[:3,3]
    def platform(points):return points@CAD_TO_WORLD.T+[0,0,H]
    def bounds(points):
        flat=points.reshape(-1,3)
        return np.r_[flat.min(0),flat.max(0)]
    parts={name:tri for g,i,name,s,rgb,tri,score in leaves if g==4}
    l_name="53.5mm L形夹爪转接件"
    names=["夹爪掌部","微张夹爪 左爪","微张夹爪 右爪",l_name]
    measured={n:bounds(local(parts[n])) for n in names}
    palm,left,right,bracket=[measured[n] for n in names]
    dl,dr=[local(parts[n]).reshape(-1,3) for n in names[1:3]]
    distal_gap=float(dl[dl[:,0]>=left[3]-2,1].min()-dr[dr[:,0]>=right[3]-2,1].max())
    assert abs(distal_gap-30)<.01
    assert abs(left[1]-right[4]-30)<.01 and abs(left[3]-palm[0]-125)<.01
    assert abs(bracket[5]-bracket[2]-53.5)<.01
    tool_local=np.array([min(left[3],right[3]),(left[1]+right[4])*.5,(left[2]+left[5]+right[2]+right[5])*.25])
    tcp=platform(cad(tool_local))
    origins=np.array([[0,0,H],[0,0,H],[-100,0,H]])
    root=ET.Element("mujoco",model="V1 B125 · 最终桌夹装配")
    ET.SubElement(root,"compiler",angle="radian")
    assets=ET.SubElement(root,"asset")
    world=ET.SubElement(root,"worldbody")
    base=ET.SubElement(world,"body",name=STAGES[0],pos=vec(origins[0]*.001))
    arm=ET.SubElement(base,"body",name=STAGES[1])
    tip=ET.SubElement(arm,"body",name=STAGES[2],pos="-.1 0 0")
    bodies=[base,arm,tip]
    angles=[np.pi,3*np.pi/4]
    for i,(body,limit) in enumerate(zip((arm,tip),angles),1):
        ET.SubElement(body,"joint",name=f"J{i}",type="hinge",axis="0 0 1",range=vec([-limit,limit]),
                      damping=str(.24 if i==1 else .15),armature=".002")
        ET.SubElement(body,"inertial",pos="-.05 0 .02" if i==1 else "-.09 0 0",
                      mass=".75" if i==1 else ".65",diaginertia=".0015 .006 .006")
    # The display meshes retain every final CAD leaf. Keep separate proxy geometry for both fingers.
    grouped=defaultdict(list)
    for group,index,name,stage,rgb,tri,scores in leaves:
        grouped[(stage,rgb)].append((platform(tri)-origins[stage])*.001)
    meshdir=args.dest/"robot/meshes"
    meshdir.mkdir(parents=True,exist_ok=True)
    for (stage,rgb),pieces in sorted(grouped.items()):
        key=f"s{stage}_{bytes(rgb).hex()}"
        tri=np.concatenate(pieces)
        write_stl(tri,meshdir/(key+".stl"))
        ET.SubElement(assets,"mesh",name=key,file=f"meshes/{key}.stl")
        ET.SubElement(bodies[stage],"geom",name=key,type="mesh",mesh=key,group="2",contype="0",
                      conaffinity="0",rgba=vec([*(np.array(rgb)/255),1]))
    def box(body,name,center,half,quat=None):
        attrs=dict(name=name,type="box",pos=vec(center*.001),size=vec(half*.001),
                   group="3",rgba=".28 .64 .63 .35")
        if quat is not None:attrs["quat"]=vec(quat)
        ET.SubElement(body,"geom",**attrs)
    # Use the installed J2 local frame for the gripper proxies, preserving the open 30 mm channel.
    from mujoco import mju_mat2Quat
    quat=np.empty(4);mju_mat2Quat(quat,np.ascontiguousarray(CAD_TO_WORLD@frame[:3,:3]).ravel())
    for n,k in zip(names,["palm","left_finger","right_finger","hanging_bracket"]):
        shape=measured[n]
        box(tip,k,platform(cad((shape[:3]+shape[3:])*.5))-origins[2],(shape[3:]-shape[:3])*.5,quat)
    for g,want,body,k in [(2,"Link 1",arm,"link1_plate"),(4,"第二节臂板 轴心至末端100mm",tip,"link2_plate")]:
        options=[row for row in leaves if row[0]==g and want.casefold() in row[2].casefold()]
        if not options and g==2:
            options=[max((row for row in leaves if row[0]==2),key=lambda r:np.ptp(r[5].reshape(-1,3),axis=0).max())]
        assert options
        row=options[0]
        bb=bounds(platform(row[5]))
        box(body,k,(bb[:3]+bb[3:])*.5-origins[row[3]],(bb[3:]-bb[:3])*.5)
    for row in leaves:
        if row[0]==0 and "LCF6-2020-200" in row[2]:
            b=bounds(platform(row[5]))
            box(base,"rail_"+str(row[1]),(b[:3]+b[3:])*.5-origins[0],(b[3:]-b[:3])*.5)
    ET.SubElement(tip,"site",name="tip",pos=vec((tcp-origins[2])*.001),quat=vec(quat),size=".002")
    l_reference=platform(np.array([-199.99873,0,-.50427]))
    ET.SubElement(tip,"site",name="preview_L_reference",pos=vec((l_reference-origins[2])*.001),size=".001")
    motors=ET.SubElement(root,"actuator")
    for i,limit in enumerate(angles,1):
        ET.SubElement(motors,"position",name=f"drive_J{i}",joint=f"J{i}",kp="20" if i==1 else "14",
                      ctrlrange=vec([-limit,limit]),forcerange="-4 4")
    ET.indent(root)
    ET.ElementTree(root).write(args.dest/"robot/robot.xml",encoding="utf-8",xml_declaration=True)
    table=make_object("table","table")
    table.update(pos=[-.11,0,-.01],size=[.50,.33,.02])
    block=make_object("marker","block")
    block.update(pos=[-.237,.110,.0125],size=[.025,.025,.025],mass=.02)
    project=Project(args.dest,dict(format_version=1,name="一代机械臂 · B125 手柄试车",
        units=dict(length="m",angle="rad",mass="kg"),coordinates="右手系，Z 向上。CAD (X,−Z,Y) 转至平台，Z 平移 62.5 mm。",
        robot="robot/robot.xml",tip="tip",base=dict(pos=[0,0,0],euler=[0,0,0]),scene=[table,block],
        timestep=.002,scripts=["scripts/01_joints.py"],physics_source="V1 B125 最终 170 实体 STEP。动力学和驱动参数为仿真估计，关节工作窗取原可动预览。"))
    extra_scripts=("scripts/02_gamepad_take.py","scripts/03_drive_load.py","scripts/04_live_gamepad.py")
    for rel in ("scripts/01_joints.py","input/gamepad.json","engineering/step-solids.json",*extra_scripts):
        dest=args.dest/rel
        if not dest.exists() and (template/rel).is_file() and dest.resolve()!=(template/rel).resolve():
            dest.parent.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(template/rel,dest)
    for rel in extra_scripts:
        if (args.dest/rel).is_file():
            project.data["scripts"].append(rel)
    project.save()
    witness=[]
    for stage,anchor in enumerate(([86,-51,22],[-78,36,14],[-192,-12,9])):
        pts=np.unique(np.vstack([r[5].reshape(-1,3) for r in leaves if r[3]==stage]).astype("f4"),axis=0)
        tree,_,raw=clouds[stage]
        candidates=pts[np.argsort(np.linalg.norm(pts-anchor,axis=1))[:800]]
        idx,sq=tree.knnSearch(np.ascontiguousarray(candidates),1,params={"checks":64})
        matches=np.flatnonzero(sq.ravel()<.022**2)
        assert len(matches)
        k=matches[0]
        witness.append(dict(stage=stage,original_preview_mm=raw[idx[k,0]].tolist(),
                            final_step_mm=candidates[k].tolist(),zero_mesh_difference_mm=float(np.sqrt(sq[k,0]))))
    cad_bounds=bounds(np.concatenate([r[5] for r in leaves]))
    assert abs(cad_bounds[1]+H)<.01
    report=dict(source=args.step.name,sha256=sha256(args.step.read_bytes()).hexdigest(),
        preview_sha256=sha256(args.preview.read_bytes()).hexdigest(),preview_vertex_stages=vertex_counts,
        frame_j2_local_to_cad_mm=frame.tolist(),source_group_counts=[43,51,14,17,45],
        stage_body_counts=dict(Counter(r[3] for r in leaves)),triangles=sum(len(r[5]) for r in leaves),
        cad_world_bounds_mm=cad_bounds.tolist(),preview_witnesses=witness,distal_gap_mm=distal_gap,
        jaw_local_bounds_mm={n:b.tolist() for n,b in measured.items()},tool_gap_mm=left[1]-right[4],
        B_mm=left[3]-palm[0],bracket_height_mm=bracket[5]-bracket[2],tcp_j2_mm=tool_local.tolist(),
        tcp_cad_mm=cad(tool_local).tolist(),tcp_world_mm=tcp.tolist(),jaw_clearance_mm=H+frame[1,3]+left[2],
        mixed_J1_group=[dict(index=i,name=n,stage=s,preview_median_distance_mm=scores)
                        for g,i,n,s,_,_,scores in leaves if g==1])
    args.report.parent.mkdir(parents=True,exist_ok=True)
    args.report.write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf8")
    print(report["stage_body_counts"],report["tcp_world_mm"],report["triangles"])


if __name__=="__main__":
    build(opt())
