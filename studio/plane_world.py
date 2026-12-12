"""Rigid registration of a measured plane (mm) to a robot world (mm)."""
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path

import cv2 as cv
import numpy as np

from .project import atomic_write, local_file


FORMAT = "armstudio.plane-world/v1"


def plane_id(plane):
    doc=plane.document("")
    # The original observations, lens, frame and exact image identify a plane refit.
    doc.pop("metrics")
    return sha256(json.dumps(doc,sort_keys=True,ensure_ascii=False,allow_nan=False).encode("utf8")).hexdigest()


def robot_id(arm):
    model=arm.waypoint_model()
    signature={k:model[k] for k in ("xml_sha256","assets_sha256","base")}
    # The isolated editor can read its own project and query the actual frozen table centres.
    # Dynamic blocks are deliberately left to the planner's scene snapshot.
    data=json.loads((Path(arm.project_dir())/"project.json").read_bytes())
    xml=local_file(Path(arm.project_dir()),data["robot"]).read_bytes()
    if sha256(xml).hexdigest()!=model["xml_sha256"]:
        raise ValueError("机器人描述已在磁盘变更，请重新加载当前工程")
    signature["xml_sha256"]=sha256(xml.replace(b"\r\n",b"\n")).hexdigest()
    observed=arm.state()["objects"]
    signature["table_frames"]={obj["name"]:{"pos":observed[obj["name"]],"euler":obj["euler"],"size":obj["size"]}
                               for obj in data["scene"] if obj["kind"]=="table"}
    return signature


def points(values,width):
    array=np.asarray(values,dtype=float)
    if array.ndim!=2 or array.shape[1]!=width or not len(array) or not np.isfinite(array).all():
        raise ValueError("点坐标维数或数值无效")
    return array


@dataclass
class WorldRegistration:
    plane_key: str
    robot: dict
    provenance: str
    rows: list
    tolerance_mm: float
    origin: np.ndarray
    axes: np.ndarray
    hull: np.ndarray
    metrics: dict

    def xyz_mm(self,board_xy,world_z_offset_mm=0.):
        xy=points(board_xy,2)
        if not np.isfinite(world_z_offset_mm):
            raise ValueError("世界 Z 偏移须为有限毫米数")
        for pt in xy:
            if cv.pointPolygonTest(self.hull,tuple(pt),True)<-.001:
                raise ValueError("点超出机器人世界配准的拟合点有效区域")
        return self.origin+xy@self.axes.T+np.array([0.,0.,world_z_offset_mm])

    def document(self):
        return dict(format=FORMAT,plane=self.plane_key,robot=self.robot,provenance=self.provenance,
                    rows=self.rows,tolerance_mm=self.tolerance_mm,units="mm",metrics=self.metrics,
                    origin_world_mm=self.origin.tolist(),board_axes_world=self.axes.T.tolist())

    def save(self,folder):
        data=(json.dumps(self.document(),ensure_ascii=False,indent=2,allow_nan=False)+"\n").encode("utf8")
        path=Path(folder)/f"plane-world-{sha256(data).hexdigest()[:14]}.json"
        if not path.resolve().is_relative_to(Path(folder).resolve()):
            raise ValueError("保存路径超出工程配准目录")
        atomic_write(path,data)
        return path


def fit_world(plane,robot,rows,tolerance_mm,provenance):
    if not isinstance(provenance,str) or not provenance.strip():
        raise ValueError("请填写世界坐标的测量来源、基准和安装说明")
    if not isinstance(rows,list) or not 4<=len(rows)<=500 or not np.isfinite(tolerance_mm) or tolerance_mm<=0:
        raise ValueError("需至少三个拟合点及一个独立留出点，容差须为正")
    if any(not isinstance(r,(list,tuple)) or len(r)!=7 or r[0] not in ("fit","check")
           or not isinstance(r[1],str) or not r[1].strip() for r in rows):
        raise ValueError("请逐行填写用途、点名、板 XY 和世界 XYZ")
    if len({r[1].strip().casefold() for r in rows})!=len(rows):
        raise ValueError("每个测点需使用独立名称，包括留出点")
    xy=points([r[2:4] for r in rows],2)
    world=points([r[4:] for r in rows],3)
    # Outer physical corners have a reprojection residual. Admit both their measured board
    # coordinates and the fitted coordinates of their observed pixels at the calibration edge.
    edge=[r for r in plane.rows if r[0]=="fit"]
    domain=cv.convexHull(np.vstack(([r[3:5] for r in edge],plane.xy_mm([r[1:3] for r in edge]))).astype(np.float32))
    if any(cv.pointPolygonTest(domain,tuple(p),True)<-.001 for p in xy):
        raise ValueError("世界测点超出已有图像平面标定的有效区域")
    for coords in (xy,world):
        distances=np.linalg.norm(coords[:,None]-coords[None,:],axis=2)
        np.fill_diagonal(distances,np.inf)
        if distances.min()<.001:
            raise ValueError("拟合与留出须使用不同的物理位置")
    train=np.array([r[0]=="fit" for r in rows])
    if train.sum()<3 or train.all():
        raise ValueError("至少需要三个拟合点和一个独立留出点")
    x,w=xy[train],world[train]
    xc,wc=x-x.mean(axis=0),w-w.mean(axis=0)
    for cloud in (xc,wc):
        singular=np.linalg.svd(cloud,compute_uv=False)
        if singular[0]<.001 or singular[1]<singular[0]*.01:
            raise ValueError("拟合点共线或接近共线，请分散布点")
    u,_,vt=np.linalg.svd(wc.T@xc,full_matrices=False)
    axes=u@vt  # An orthonormal 3×2 basis keeps measured mm lengths unchanged.
    origin=w.mean(axis=0)-axes@x.mean(axis=0)
    clean=[[r[0],r[1].strip(),*p.tolist(),*q.tolist()] for r,p,q in zip(rows,xy,world)]
    registration=WorldRegistration(plane_id(plane),robot,provenance.strip(),clean,float(tolerance_mm),origin,axes,
                                   cv.convexHull(x.astype(np.float32)),{})
    delta=np.linalg.norm(registration.xyz_mm(xy)-world,axis=1)
    for name,mask in (("fit",train),("check",~train)):
        errors=delta[mask]
        registration.metrics[name]=dict(count=int(mask.sum()),rms_mm=float(np.sqrt(np.mean(errors**2))),max_mm=float(errors.max()))
    if delta.max()>tolerance_mm:
        i=int(delta.argmax())
        raise ValueError(f"{clean[i][1]} 的三维残差 {delta[i]:.3f} mm 超过 {tolerance_mm:g} mm")
    return registration


def load_world(path,plane,robot):
    with Path(path).open("rb") as f:
        data=f.read(1_000_001)
    if len(data)>1_000_000:
        raise ValueError("配准文件过大")
    doc=json.loads(data)
    if not isinstance(doc,dict) or doc.get("format")!=FORMAT or doc.get("units")!="mm":
        raise ValueError("世界配准格式或单位不匹配")
    if doc.get("plane")!=plane_id(plane):
        raise ValueError("原图、工作坐标系或平面标定已改变，请重新登记")
    if doc.get("robot")!=robot:
        raise ValueError("机器人模型、基座安装或台面基准已改变，请重新测量世界点")
    return fit_world(plane,robot,doc["rows"],doc["tolerance_mm"],doc["provenance"])
