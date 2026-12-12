"""Batch mounting of visual STL/OBJ parts exported in a common CAD frame."""
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import xml.etree.ElementTree as ET

import mujoco as mj
import numpy as np

from . import robot
from .assembly_view import world_bounds
from .control import Session
from .project import Project,atomic_write,local_file


HISTORY="cad_part_imports"
UNITS={"mm":.001,"cm":.01,"m":1.}
ORIENTATIONS={"xyz":np.eye(3),"y_up":np.array([[1.,0.,0.],[0.,0.,-1.],[0.,1.,0.]])}


def digest(data):
    return sha256(data).hexdigest()


def write_asset(folder,relative,content):
    path=(folder/relative).resolve()
    if not path.is_relative_to(folder.resolve()):
        raise ValueError("分件资源路径越出工程")
    if path.exists():
        if not path.is_file() or path.read_bytes()!=content:
            raise ValueError(f"资源名称已存在且内容不同：{relative}")
    else:
        atomic_write(path,content)


class AssemblyPose:
    def __init__(self,session):
        self.session=session
        self.manifest=deepcopy(session.project.data)
        self.root=session.project.root.resolve()
        self.robot_source=local_file(self.root,self.manifest["robot"]).relative_to(self.root).as_posix()
        e=session.engine
        self.files={k[7:]:v for k,v in e._recording_files.items() if k.startswith("source/") and k!="source/project.json"}
        self.qpos=e.data.qpos.copy()
        self.stamp=session.clock
        self.frames={None:(np.zeros(3),np.eye(3))}
        for n in robot.describe(session.project)["links"]:
            b=e.model.body(n).id
            self.frames[n]=(e.data.xpos[b].copy(),e.data.xmat[b].reshape(3,3).copy())

    def relative(self,source,target,orientation,offset_mm):
        if source not in self.frames or not target or target not in self.frames or orientation not in ORIENTATIONS:
            raise ValueError("请指定有效的来源坐标系、挂载连杆与 CAD 轴向")
        offset=np.asarray(offset_mm,dtype=float)
        if offset.shape!=(3,) or not np.isfinite(offset).all():
            raise ValueError("CAD 原点偏移需要三个有限毫米数")
        p,r=self.frames[source]
        t,s=self.frames[target]
        return s.T@(p+r@(offset/1000)-t),s.T@r@ORIENTATIONS[orientation]


class BatchPreview:
    def __init__(self,pose,paths,source,target,unit,orientation="xyz",offset_mm=(0,0,0),
                 *, mounts=None, workspace=None):
        paths=[Path(p).resolve() for p in paths]
        if not paths or len(set(paths))!=len(paths) or unit not in UNITS:
            raise ValueError("请至少选一个不重复的网格，并指定单位")
        if any(p.suffix.lower() not in (".stl",".obj") or not p.is_file() for p in paths):
            raise ValueError("每个分件必须为存在的 STL 或 OBJ 文件")
        self.pose,self.target=pose,target
        self.mounts = mounts or {}
        self.provenance={"source_frame":source,"target_link":target,"units":unit,"axes":orientation,
                         "offset_mm":list(offset_mm),"frozen_sim_s":pose.stamp,"source_filenames":[p.name for p in paths]}
        self.translation,self.rotation=pose.relative(source,target,orientation,offset_mm)
        self.temp=TemporaryDirectory(prefix="armstudio-cad-",dir=workspace)
        self.session=None
        try:
            self.stage=Project(Path(self.temp.name),deepcopy(pose.manifest))
            self.stage.data["robot"]=pose.robot_source
            self.stage.data["scripts"]=[]
            for rel,content in pose.files.items():
                write_asset(self.stage.root,rel,content)
            self.add(paths,unit)
            self.session=Session(self.stage)
            self.apply_pose()
        except BaseException:
            self.close()
            raise

    def add(self,paths,unit):
        p=self.stage
        xml=ET.fromstring(robot.read_robot(p))
        asset=xml.find("asset")
        if asset is None:
            asset=ET.SubElement(xml,"asset")
        compiler=xml.find("compiler")
        meshdir=Path(compiler.get("meshdir",compiler.get("assetdir","")))
        directory=(p.root/Path(p.data["robot"]).parent/meshdir).resolve()
        if not directory.is_relative_to(p.root):
            raise ValueError("模型 meshdir 须位于工程内")
        self.geoms=[]
        self.new_files={}
        for path in paths:
            spec=self.mounts.get(path,{})
            target=spec.get("body",self.target)
            b=robot._body(xml,target)
            for geom in b.findall("geom"):
                if geom.get("name")==target+"_proxy":
                    geom.set("group","3")
            translation,rotation=self.pose.relative(self.provenance["source_frame"],target,
                                                   self.provenance["axes"],self.provenance["offset_mm"])
            quat=np.empty(4)
            mj.mju_mat2Quat(quat,np.ascontiguousarray(rotation).ravel())
            raw=path.read_bytes()
            file=Path("cad_parts")/(digest(raw)[:20]+path.suffix.lower())
            rel=(directory/file).relative_to(p.root).as_posix()
            write_asset(p.root,rel,raw)
            self.new_files[rel]=raw
            mesh=robot._identifier(xml,"mesh",spec.get("name",path.stem))
            ET.SubElement(asset,"mesh",name=mesh,file=file.as_posix(),scale=robot._vec([UNITS[unit]]*3,3))
            geom=robot._identifier(xml,"geom",mesh+"_visual")
            color=spec.get("rgba") or [.12,.73,.66,1]
            ET.SubElement(b,"geom",name=geom,type="mesh",mesh=mesh,pos=robot._vec(translation,3),
                          quat=robot._vec(quat,4),group="2",contype="0",conaffinity="0",mass="0",rgba=robot._vec(color,4))
            self.geoms.append(geom)
        robot._store(p,xml,p.data["tip"])
        self.revision=p.data["robot"]
        self.new_files[self.revision]=local_file(p.root,self.revision).read_bytes()

    def apply_pose(self,joint=None,value=None):
        e=self.session.engine
        e.data.qpos[:]=self.pose.qpos
        if joint is not None:
            j=e._joints[joint]
            if not np.isfinite(value) or not j.minimum<=value<=j.maximum:
                raise ValueError("预览关节值超出限位")
            e.data.qpos[j.q]=value
            # Preserve the project's equality-linked fingers in the kinematic preview.
            for follower,(master,poly) in e._coupling.items():
                a,f=e._joints[master],e._joints[follower]
                e.data.qpos[f.q]=e.model.qpos0[f.q]+np.polynomial.polynomial.polyval(e.data.qpos[a.q]-e.model.qpos0[a.q],poly)
        mj.mj_forward(e.model,e.data)

    def bounds(self):
        e=self.session.engine
        bb=np.array([world_bounds(e.model,e.data,e.model.geom(n).id) for n in self.geoms])
        low,high=bb[:,0].min(axis=0),bb[:,1].max(axis=0)
        return ((low+high)*.5).tolist(),(high-low).tolist()

    def install(self,project):
        pose=self.pose
        before=pose.manifest["robot"]
        if project.root.resolve()!=pose.root or project.data["robot"]!=before:
            raise ValueError("机器人版本已改变，请重新冻结姿态并预览")
        for rel,raw in pose.files.items():
            if local_file(project.root,rel).read_bytes()!=raw:
                raise ValueError(f"原模型资源已变更，请重新载入：{rel}")
        for rel,content in self.new_files.items():
            write_asset(project.root,rel,content)
        history=project.data.get(HISTORY,[])
        if not history or history[-1]["after"]!=before:
            history=[]
        record={"before":before,"after":self.revision,"previous_sha256":digest(pose.files[pose.robot_source]),
                "sha256":digest(self.new_files[self.revision]),"geoms":self.geoms,
                "import":self.provenance,"target_local_origin_m":self.translation.tolist(),
                "target_local_rotation":self.rotation.tolist()}
        project.data[HISTORY]=[*history[-19:],record]
        project.data["robot"]=self.revision

    def close(self):
        if self.session is not None:
            self.session.close()
            self.session=None
        self.temp.cleanup()


def undo(project):
    history=project.data.get(HISTORY,[])
    if not history or history[-1]["after"]!=project.data["robot"]:
        raise ValueError("当前机器人版本没有可撤销的批量分件导入")
    row=history[-1]
    for field,checksum in (("before","previous_sha256"),("after","sha256")):
        if digest(local_file(project.root,row[field]).read_bytes())!=row[checksum]:
            raise ValueError("模型版本文件已改变，撤销将覆盖其他修改")
    project.data["robot"]=row["before"]
    if len(history)>1:
        project.data[HISTORY]=history[:-1]
    else:
        project.data.pop(HISTORY)
