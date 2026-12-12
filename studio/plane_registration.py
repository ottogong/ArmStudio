"""Image-bound planar registration in millimetres. Fit and check points are disjoint."""
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path

import cv2 as cv
import numpy as np

from .calibration import Board, calibration_arrays
from .project import atomic_write
from .vision import bgr_image, read_image


FORMAT = "armstudio.plane-registration/v1"


def image_identity(image, source):
    raw=bgr_image(image)
    if not isinstance(source,str) or not source.strip():
        raise ValueError("请填写图像来源或相机标识")
    return {"width":raw.shape[1], "height":raw.shape[0], "source":source.strip(),
            "pixels_sha256":sha256(memoryview(np.ascontiguousarray(raw))).hexdigest()}


def pairs(values):
    pts=np.asarray(values,np.float64)
    if pts.ndim!=2 or pts.shape[1]!=2 or not len(pts) or not np.isfinite(pts).all():
        raise ValueError("坐标须为有限的 N×2 数组")
    return pts


def project(H, points):
    out=np.column_stack((points,np.ones(len(points))))@H.T
    if np.any(abs(out[:,2])<1e-12):
        raise ValueError("映射接近射影无穷远点")
    return out[:,:2]/out[:,2,None]


def nondegenerate(uv,xy):
    def normalize(points):
        centered=points-points.mean(axis=0)
        radii=np.linalg.svd(centered,compute_uv=False)
        if radii[0]<1e-9 or radii[1]<.001*radii[0]:
            raise ValueError("点接近共线，请分布到工作区四周")
        return centered / np.sqrt((centered**2).sum(axis=1).mean())
    a,b=normalize(uv),normalize(xy)
    z=np.zeros_like(a[:,0])
    x,y=a.T
    X,Y=b.T
    A=np.vstack((np.column_stack((x,y,z+1,z,z,z,-X*x,-X*y,-X)),
                 np.column_stack((z,z,z,x,y,z+1,-Y*x,-Y*y,-Y))))
    s=np.linalg.svd(A,compute_uv=False)
    if s[7]<1e-6*s[0]:
        raise ValueError("点对的几何约束退化，请核对点序并更换控制点")


@dataclass
class Registration:
    identity: dict
    frame: str
    rows: list
    tolerance_mm: float
    orientation: int
    lens: dict | None
    H: np.ndarray
    inverse: np.ndarray
    hull: np.ndarray
    sign: int
    metrics: dict

    def corrected(self,uv):
        if self.lens is None:
            return uv
        K,D=calibration_arrays(self.lens)
        return cv.undistortPoints(uv[:,None,:],K,D,P=K).reshape(-1,2)

    def original(self,uv):
        if self.lens is None:
            return uv
        K,D=calibration_arrays(self.lens)
        rays=np.column_stack((uv,np.ones(len(uv))))@np.linalg.inv(K).T
        return cv.projectPoints(rays,np.zeros(3),np.zeros(3),K,D)[0].reshape(-1,2)

    def bounds(self,uv):
        for p in uv:
            if cv.pointPolygonTest(self.hull,tuple(p),True)<-.0005:
                raise ValueError("点超出拟合点凸包的有效区域")

    def xy_mm(self,raw_uv):
        raw=pairs(raw_uv)
        if (raw<0).any() or (raw[:,0]>=self.identity["width"]).any() or (raw[:,1]>=self.identity["height"]).any():
            raise ValueError("坐标超出原图像素区域")
        uv=self.corrected(raw)
        self.bounds(uv)
        return project(self.H,uv)

    def pixels(self,xy_mm):
        uv=project(self.inverse,pairs(xy_mm))
        self.bounds(uv)
        raw=self.original(uv)
        if not np.isfinite(raw).all() or (raw<0).any() or (raw[:,0]>=self.identity["width"]).any() or (raw[:,1]>=self.identity["height"]).any():
            raise ValueError("反查位置超出原始图像视场")
        return raw

    def document(self,reference):
        return dict(format=FORMAT,image=self.identity,reference=reference,frame=self.frame,
                    units="mm",rows=self.rows,tolerance_mm=self.tolerance_mm,
                    orientation=self.orientation,lens=self.lens,metrics=self.metrics)

    def save(self,folder,image,stem="plane"):
        folder=Path(folder)
        if image_identity(image,self.identity["source"])!=self.identity:
            raise ValueError("保存图像与已检验的原帧不一致")
        if not stem or Path(stem).name!=stem or stem in (".",".."):
            raise ValueError("请输入单个配准文件名")
        digest=self.identity["pixels_sha256"]
        rel="images/"+digest+".png"
        raw_image=(folder/rel).resolve()
        if not raw_image.is_relative_to(folder.resolve()):
            raise ValueError("工程参考图路径越界")
        if not raw_image.exists() or image_identity(read_image(raw_image),self.identity["source"])!=self.identity:
            ok,encoded=cv.imencode(".png",image)
            if not ok:
                raise OSError("参考图像编码失败")
            atomic_write(raw_image,encoded.tobytes())
        doc=self.document(rel)
        data=(json.dumps(doc,ensure_ascii=False,indent=2,allow_nan=False)+"\n").encode("utf8")
        path=folder/(stem+"-"+sha256(data).hexdigest()[:12]+".json")
        if not path.resolve().is_relative_to(folder.resolve()):
            raise ValueError("输出标定路径越界")
        atomic_write(path,data)
        return path


def solve(image,source,frame,rows,tolerance_mm=2.,orientation=0,lens=None):
    identity=image_identity(image,source)
    if not isinstance(frame,str) or not frame.strip():
        raise ValueError("请给工作坐标系命名并说明轴向")
    if not np.isfinite(tolerance_mm) or tolerance_mm<=0 or orientation not in (-1,0,1):
        raise ValueError("误差限须为正，取向须为 −1、0 或 +1")
    if not isinstance(rows,(tuple,list)) or not 5<=len(rows)<=2000:
        raise ValueError("至少 4 个拟合点和 1 个独立留出点，上限 2000 点")
    if any(not isinstance(r,(tuple,list)) or len(r)!=5 or r[0] not in ("fit","check") for r in rows):
        raise ValueError("点记录须包含用途、u、v、X、Y")
    train=np.array([r[0]=="fit" for r in rows])
    if train.sum()<4 or train.all():
        raise ValueError("至少 4 个拟合点和 1 个独立留出点")
    uv=pairs([r[1:3] for r in rows])
    xy=pairs([r[3:5] for r in rows])
    if (uv<0).any() or (uv[:,0]>identity["width"]-1).any() or (uv[:,1]>identity["height"]-1).any():
        raise ValueError("像素坐标超出原始图像尺寸")
    for points,minimum in ((uv,.15),(xy,1e-6)):
        for index,p in enumerate(points[:-1]):
            if np.any(np.linalg.norm(points[index+1:]-p,axis=1)<=minimum):
                raise ValueError("拟合点和留出点必须各自对应不同的物理位置与原图像素")
    if lens is not None:
        K,D=calibration_arrays(lens)
        if lens["image_size"]!=[identity["width"],identity["height"]]:
            raise ValueError("镜头标定原始尺寸与图像不符，请核对镜头模式")
        lens={"camera_matrix":K.tolist(),"dist_coeffs":D.tolist(),"image_size":lens["image_size"]}
    result=Registration(identity,frame.strip(),[list(r) for r in rows],float(tolerance_mm),orientation,
                        lens,None,None,None,0,{})
    clean=result.corrected(uv)
    nondegenerate(clean[train],xy[train])
    H,_=cv.findHomography(clean[train],xy[train],0)
    if H is None or not np.isfinite(H).all():
        raise ValueError("无法求解有效单应矩阵")
    try:
        result.inverse=np.linalg.inv(H)
    except np.linalg.LinAlgError as exc:
        raise ValueError("单应矩阵不可逆") from exc
    result.H=H
    result.hull=cv.convexHull(clean[train].astype(np.float32))
    den=np.column_stack((result.hull[:,0],np.ones(len(result.hull))))@H[2]
    if min(abs(den))<1e-10 or min(den)*max(den)<=0:
        raise ValueError("有效区域内出现投影折返，请核对点对顺序")
    result.sign=int(np.sign(np.linalg.det(H)/den.mean()**3))
    if orientation and orientation!=result.sign:
        raise ValueError("工作轴向与指定取向相反，请检查原点与 X、Y 方向")
    result.bounds(clean[~train])
    err_mm=np.linalg.norm(project(H,clean)-xy,axis=1)
    err_px=np.linalg.norm(result.original(project(result.inverse,xy))-uv,axis=1)
    def metric(mask):
        return {"count":int(mask.sum()),"rms_mm":float(np.sqrt(np.mean(err_mm[mask]**2))),
                "max_mm":float(err_mm[mask].max()),"rms_px":float(np.sqrt(np.mean(err_px[mask]**2))),
                "max_px":float(err_px[mask].max())}
    result.metrics={"fit":metric(train),"check":metric(~train),"error_mm":err_mm.tolist(),"error_px":err_px.tolist()}
    if np.max(err_mm)>tolerance_mm:
        raise ValueError(f"超过 {tolerance_mm:g} mm 容差。拟合最大 {err_mm[train].max():.3f} mm，留出最大 {err_mm[~train].max():.3f} mm")
    return result


def read_document(path):
    with Path(path).open("rb") as f:
        data=f.read(2*1024*1024+1)
    if len(data)>2*1024*1024:
        raise ValueError("配准文件超过 2 MiB")
    try:
        doc=json.loads(data)
    except RecursionError as exc:
        raise ValueError("配准文件嵌套过深") from exc
    if not isinstance(doc,dict) or doc.get("format")!=FORMAT or doc.get("units")!="mm":
        raise ValueError("不是支持的毫米平面配准文件")
    return doc


def load_registration(path,image,source):
    doc=read_document(path)
    if image_identity(image,source)!=doc.get("image"):
        raise ValueError("原始图像内容、尺寸或相机来源不匹配，请重新配准")
    return solve(image,source,doc["frame"],doc["rows"],doc["tolerance_mm"],doc["orientation"],doc["lens"])


def load_reference(path):
    path=Path(path).resolve()
    doc=read_document(path)
    ref=Path(doc["reference"])
    if ref.is_absolute() or not (path.parent/ref).resolve().is_relative_to(path.parent):
        raise ValueError("参考图必须位于配准工程目录")
    image=read_image(path.parent/ref)
    return image,load_registration(path,image,doc["image"]["source"])


def chess_rows(image,cols,rows,gap_mm):
    Board("chessboard",cols,rows,gap_mm).validate()
    ok,points=cv.findChessboardCornersSB(cv.cvtColor(image,cv.COLOR_BGR2GRAY),(cols,rows),cv.CALIB_CB_NORMALIZE_IMAGE)
    if not ok:
        raise ValueError("没有检测到指定内角行列的完整棋盘")
    result=[]
    for i,(u,v) in enumerate(points.reshape(-1,2)):
        x,y=i%cols,i//cols
        role="fit" if x in (0,cols-1) or y in (0,rows-1) else "check"
        result.append([role,float(u),float(v),x*gap_mm,y*gap_mm])
    return result


def desk_rows(image):
    from .pocket_vision import DESK,MARKERS
    from .vision_source import Processor
    _,tags=Processor("markers").apply({"bgr":image},0)
    ids=tags["ids"]
    if any(ids.count(tag)!=1 for tag,_ in MARKERS):
        raise ValueError("需要同时唯一识别桌码 7、8、9、10")
    corners=dict(zip(ids,tags["corners_px"]))
    return [["fit",*corners[tag][idx],float(x),float(y)] for (tag,idx),(x,y,_) in zip(MARKERS,DESK)]
