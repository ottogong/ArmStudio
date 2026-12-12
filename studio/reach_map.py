"""在冻结场景内采样正运动学和接触，按世界坐标切片；内部单位 m/rad。"""
import csv
from dataclasses import dataclass
from io import StringIO
from math import floor, isfinite, isqrt

import numpy as np

from .collision_planning import KIND_LABEL
from .project import atomic_write


def configurations(scene, budget):
    """一到二维含端点的均匀网格，更高维按每一轴分层抽样。索引 0 为实际起态。"""
    if type(budget) is not int or not 16 <= budget <= 100000:
        raise ValueError("姿态预算须为 16 至 100000 之间的整数")
    lo,hi = scene.low,scene.high
    if not np.isfinite([lo,hi]).all() or np.any(hi<=lo):
        raise ValueError("所选主动关节须有有限且有宽度的工作范围")
    d=len(lo)
    mid=(lo+hi)/2
    n=budget-1
    if d==1:
        generated=np.linspace(lo,hi,n)
    elif d==2:
        side=isqrt(n)
        x,y=np.meshgrid(np.linspace(lo[0],hi[0],side),np.linspace(lo[1],hi[1],side),indexing="ij")
        generated=np.column_stack((x.ravel(),y.ravel()))
    else:
        corners=[lo,hi,mid]
        for j in range(d):
            for bound in (lo,hi):
                edge=mid.copy()
                edge[j]=bound[j]
                corners.append(edge)
        extras=np.array(corners[:n])
        count=n-len(extras)
        if count:
            random=np.random.default_rng(202612)
            u=np.column_stack([(random.permutation(count)+random.random(count))/count for _ in range(d)])
            generated=np.vstack((extras,lo+u*(hi-lo)))
        else:
            generated=extras
    poses=np.vstack((scene.start,generated))
    _,indices=np.unique(poses,axis=0,return_index=True)
    return poses[np.sort(indices)]


@dataclass
class Samples:
    scene: object
    q: np.ndarray
    xyz: np.ndarray
    reasons: list

    def section(self, axes=(0,1), pitch=.01, center=None, thickness=.01):
        if tuple(axes) not in ((0,1),(0,2),(1,2)):
            raise ValueError("投影须为 XY、XZ 或 YZ")
        if not isfinite(pitch) or pitch<=0 or not isfinite(thickness) or thickness<=0:
            raise ValueError("网格边长和切片厚度须大于零")
        normal=3-sum(axes)
        if center is not None and not isfinite(center):
            raise ValueError("切片位置须为有限值")
        keep=np.arange(len(self.q)) if center is None else np.flatnonzero(
            np.abs(self.xyz[:,normal]-center)<=thickness/2+1e-12)
        cells={}
        # Prefer a valid sample nearest the centre of its square, breaking ties in input order.
        for idx in keep:
            x,y=self.xyz[idx,list(axes)]
            key=(floor(x/pitch),floor(y/pitch))
            cell=cells.setdefault(key,Cell())
            dist=(x/pitch-key[0]-.5)**2+(y/pitch-key[1]-.5)**2
            if self.reasons[idx]:
                cell.blocked+=1
                if dist<cell.blocked_score:
                    cell.blocked_score,cell.blocked_index=dist,int(idx)
            else:
                cell.clear+=1
                if dist<cell.clear_score:
                    cell.clear_score,cell.clear_index=dist,int(idx)
        return Section(self,tuple(axes),pitch,center,thickness,keep,cells)


@dataclass
class Cell:
    clear: int=0
    blocked: int=0
    clear_index: int | None=None
    blocked_index: int | None=None
    clear_score: float=float("inf")
    blocked_score: float=float("inf")


@dataclass
class Section:
    samples: Samples
    axes: tuple
    pitch: float
    center: float | None
    thickness: float
    indices: np.ndarray
    cells: dict

    def nearest_clear(self,target):
        """当前可见切片中的实采无接触姿态，距离按三维世界坐标计算。"""
        target=np.asarray(target,dtype=float)
        if target.shape!=(3,) or not np.isfinite(target).all():
            raise ValueError("查询位置须为有限世界 XYZ")
        ids=np.array([i for i in self.indices if not self.samples.reasons[i]],dtype=int)
        if not len(ids):
            return None
        e=self.samples.xyz[ids]-target
        j=int(np.argmin(np.einsum("ij,ij->i",e,e)))
        return int(ids[j]),float(np.linalg.norm(e[j]))

    def export(self,path):
        data=self.samples
        scene=data.scene
        stream=StringIO(newline="")
        writer=csv.writer(stream)
        names=["joint_"+n+("_rad" if scene.joints[n].kind=="hinge" else "_m") for n in scene.names]
        writer.writerow(["sample","plane","slice_center_m","slice_thickness_m","cell_edge_m",
            "cell_u","cell_v","x_m","y_m","z_m","contact_or_limit",*names])
        plane="".join("XYZ"[i] for i in self.axes)
        for i in self.indices:
            x=data.xyz[i]
            u,v=(floor(x[j]/self.pitch) for j in self.axes)
            writer.writerow([i,plane,self.center,self.thickness if self.center is not None else None,
                self.pitch,u,v,*x," | ".join(data.reasons[i]),*data.q[i]])
        atomic_write(path,stream.getvalue().encode("utf-8-sig"))


def sample(scene, budget=4096, *, cancelled=None, progress=None):
    q=configurations(scene,budget)
    xyz=np.empty((len(q),3),dtype=float)
    reasons=[]
    labels={}
    try:
        for i,pose in enumerate(q):
            if cancelled and cancelled():
                raise InterruptedError("工作空间采样已中止")
            xyz[i]=scene.pose(pose)
            issues=[KIND_LABEL[h["kind"]]+" · "+" ↔ ".join(h["pair"]) for h in scene.contacts(scene.data)]
            follower=scene.exceeded_follower()
            if follower:
                issues.append("从动关节超限 · "+follower)
            for j,name in enumerate(scene.names):
                if not scene.low[j]-1e-8<=pose[j]<=scene.high[j]+1e-8:
                    issues.append("主动关节超限 · "+name)
            reason=tuple(sorted(issues))
            reasons.append(labels.setdefault(reason,reason))
            if progress and (i%64==0 or i+1==len(q)):
                progress(i+1,len(q))
    finally:
        scene.pose(scene.start)
    return Samples(scene,q,xyz,reasons)
