"""从多视角板面图片估计针孔内参及五项 Brown 畸变，板面坐标单位 mm。"""
from dataclasses import asdict, dataclass
from math import isfinite
import os
from pathlib import Path

import cv2 as cv
import numpy as np

from .vision import read_image

DICTIONARIES=("DICT_4X4_50","DICT_4X4_100","DICT_5X5_100","DICT_5X5_250","DICT_6X6_250")
IMAGE_EXTENSIONS={".png",".jpg",".jpeg",".bmp",".tif",".tiff",".webp"}


@dataclass(frozen=True)
class Board:
    kind: str="chessboard"
    cols: int=9
    rows: int=6
    square_mm: float=25.
    marker_mm: float=17.
    dictionary: str="DICT_4X4_50"
    legacy: bool=False

    def validate(self):
        if (self.kind not in ("chessboard","charuco") or not 3<=self.cols<=60 or not 3<=self.rows<=60
                or not isfinite(self.square_mm) or self.square_mm<=0):
            raise ValueError("请检查板型、行列数和格长（毫米）")
        if self.kind=="charuco":
            if self.dictionary not in DICTIONARIES or not 0<self.marker_mm<self.square_mm:
                raise ValueError("ChArUco 标记边长须小于格长，并选择有效字典")
            if self.cols*self.rows//2>int(self.dictionary.rsplit("_",1)[1]):
                raise ValueError("所选字典的标记数不足以排满此板")

    def charuco(self):
        dictionary=cv.aruco.getPredefinedDictionary(getattr(cv.aruco,self.dictionary))
        board=cv.aruco.CharucoBoard((self.cols,self.rows),self.square_mm,self.marker_mm,dictionary)
        board.setLegacyPattern(self.legacy)
        return board


@dataclass
class View:
    path: Path
    name: str
    size: tuple
    obj: np.ndarray
    uv: np.ndarray
    reason: str


def detect_views(paths,board,cancelled=lambda:False):
    board.validate()
    paths=list(dict.fromkeys(Path(p).resolve() for p in paths))
    if not paths:
        raise ValueError("请选择照片或含图像的目录")
    try:
        base=Path(os.path.commonpath([p.parent for p in paths]))
    except ValueError:
        base=None
    if board.kind=="charuco":
        charuco=board.charuco()
        detector=cv.aruco.CharucoDetector(charuco)
        grid=charuco.getChessboardCorners()
    else:
        grid=np.zeros((board.rows*board.cols,3),np.float32)
        grid[:,:2]=np.mgrid[:board.cols,:board.rows].T.reshape(-1,2)*board.square_mm
    views=[]
    for index,path in enumerate(paths):
        if cancelled():
            raise InterruptedError("已取消角点检测")
        uv,obj=np.empty((0,2),np.float32),np.empty((0,3),np.float32)
        size=()
        try:
            image=read_image(path)
            size=image.shape[1::-1]
            gray=cv.cvtColor(image,cv.COLOR_BGR2GRAY)
            if board.kind=="chessboard":
                found,points=cv.findChessboardCornersSB(gray,(board.cols,board.rows),cv.CALIB_CB_NORMALIZE_IMAGE)
                if found:
                    obj,uv=grid,points.reshape(-1,2)
            else:
                points,ids,_,_=detector.detectBoard(gray)
                if ids is not None and len(ids)>=6 and not charuco.checkCharucoCornersCollinear(ids):
                    obj,uv=grid[ids.ravel()],points.reshape(-1,2)
            reason="" if len(uv) else "未找到足够的板内角点"
        except (ValueError,OSError,cv.error) as exc:
            reason=str(exc)
        name=path.relative_to(base).as_posix() if base is not None else f"{index+1}-{path.name}"
        views.append(View(path,name,size,obj,uv,reason))
    return views


def coverage(points,size):
    return 100*cv.contourArea(cv.convexHull(points.astype(np.float32)))/(size[0]*size[1]) if len(points) else 0.


def _check_planar_views(views,size):
    # Zhang 平面约束 h1ᵀ B h2=0、h1ᵀ B h1=h2ᵀ B h2。重复同一视角不能解出内参。
    def products(p,q):
        a,b,c=p
        d,e,f=q
        return np.array([a*d,a*e+b*d,b*e,c*d+a*f,c*e+b*f,c*f])
    constraints=[]
    for v in views:
        uv=(v.uv-np.array(size)/2)/max(size)
        H=cv.findHomography(v.obj[:,:2],uv,0)[0]
        if H is None:
            raise ValueError(f"{v.name} 的角点不足以确定板平面")
        a,b=H[:,0],H[:,1]
        for row in (products(a,b),products(a,a)-products(b,b)):
            constraints.append(row/max(np.linalg.norm(row),1e-15))
    singular=np.linalg.svd(constraints,compute_uv=False)
    if singular[4] < 1e-5*singular[0]:
        raise ValueError("拟合视角的平面约束不足，请加入其他倾角和位置的图片")


def fit(views,roles,board,mode="",cancelled=lambda:False):
    board.validate()
    if len(views)!=len(roles) or any(r not in {"fit","holdout","exclude"} for r in roles):
        raise ValueError("每张图片需指定拟合、留出或排除")
    training=[v for v,r in zip(views,roles) if r=="fit" and len(v.uv)]
    included=[v for v,r in zip(views,roles) if r!="exclude" and len(v.uv)]
    if len(training)<3:
        raise ValueError("至少需要三个检测成功的拟合视角，请改变标定板朝向和位置")
    size=training[0].size
    if any(v.size!=size for v in included):
        raise ValueError("拟合及留出照片尺寸必须相同，请排除其他尺寸或另开一组")
    if cancelled():
        raise InterruptedError("已取消计算")
    _check_planar_views(training,size)
    rms,K,D,rvecs,tvecs=cv.calibrateCamera([v.obj for v in training],[v.uv for v in training],size,None,None)
    if not np.isfinite(K).all() or not np.isfinite(D).all() or not isfinite(rms) or min(K[0,0],K[1,1])<=0:
        raise ValueError("求解退化，请增加位置与倾角不同的清晰视角")
    poses={v.name:(r,t) for v,r,t in zip(training,rvecs,tvecs)}
    errors={"fit":{},"holdout":{},"exclude":{}}
    holdout_sq=holdout_n=0
    for v,role in zip(views,roles):
        if cancelled():
            raise InterruptedError("已取消计算")
        if not len(v.uv) or v.size!=size:
            continue
        if role=="fit":
            r,t=poses[v.name]
        else:
            ok,r,t=cv.solvePnP(v.obj,v.uv,K,D)
            if not ok:
                continue
        pred=cv.projectPoints(v.obj,r,t,K,D)[0].reshape(-1,2)
        sq=np.sum((pred.astype(float)-v.uv)**2)
        errors[role][v.name]=float(np.sqrt(sq/len(pred)))
        if role=="holdout":
            holdout_sq+=sq
            holdout_n+=len(pred)
    points=np.concatenate([v.uv for v in training])
    bins=np.clip((points/size*np.array([8,6])).astype(int),[0,0],[7,5])
    result=dict(image_size=list(size),camera_matrix=K.tolist(),dist_coeffs=D.ravel().tolist(),
                camera_model="OpenCV pinhole, k1 k2 p1 p2 k3",mode=mode.strip() or "未记录镜头型号、焦段与对焦状态",
                board=asdict(board) if board.kind=="charuco" else dict(kind=board.kind,cols=board.cols,
                        rows=board.rows,square_mm=board.square_mm),rms_px=float(rms),per_view_rms_px=errors["fit"],
                holdout_rms_px=float(np.sqrt(holdout_sq/holdout_n)) if holdout_n else None,
                holdout_per_view_rms_px=errors["holdout"],excluded_per_view_rms_px=errors["exclude"],
                used_images=[v.name for v in training],holdout_images=[v.name for v,r in zip(views,roles) if r=="holdout"],
                excluded_images=[v.name for v,r in zip(views,roles) if r=="exclude"],
                coverage_hull_percent=coverage(points,size),covered_cells_8x6=len(np.unique(bins,axis=0)),
                square_mm=board.square_mm)
    if board.kind=="chessboard":
        result["pattern_inner_corners"]=[board.cols,board.rows]
    return result


def calibration_arrays(data,size=None):
    K=np.asarray(data["camera_matrix"],float)
    D=np.asarray(data["dist_coeffs"],float).ravel()
    source=data["image_size"]
    if (len(source)!=2 or any(type(n) is not int or n<=0 for n in source)
            or K.shape!=(3,3) or not np.isfinite(K).all() or min(K[0,0],K[1,1])<=0
            or not np.allclose(K[2],[0,0,1]) or len(D) not in (4,5,8,12,14) or not np.isfinite(D).all()):
        raise ValueError("标定须包含有效原始尺寸、针孔内参和 OpenCV 畸变系数")
    if size:
        w,h=size
        if not np.isclose(w/h,source[0]/source[1],rtol=.001):
            raise ValueError("当前画面与标定的宽高比不同，请选用同视场标定")
        sx,sy=w/source[0],h/source[1]
        K=np.array([[sx,0,(sx-1)/2],[0,sy,(sy-1)/2],[0,0,1]])@K
    return K,D
