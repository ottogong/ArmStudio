"""三维回放镜头关键帧。保存 MuJoCo 世界或归档刚体局部坐标，长度单位 m。"""
from bisect import bisect_left, bisect_right
from dataclasses import asdict, dataclass, replace
import json
from math import exp, isfinite, log
from numbers import Real
from pathlib import Path

import numpy as np

from .project import atomic_write

SCHEMA="armstudio.view-track/v1"
TIME_TOL=1e-9


def follow_targets(replay):
    e=replay._engine
    options={"world":"世界坐标","tip":"工具末端"}
    options.update({"object:"+n:"场景 · "+n for n in e._objects})
    omitted={0,*e._objects.values()}
    for i in range(e.model.nbody):
        name=e.model.body(i).name
        if name and i not in omitted and name!="__studio_mount":
            options["body:"+name]="连杆 · "+name
    return options


def _anchor(replay,follow):
    engine=replay._engine
    m,d=engine.model,engine.data
    if follow=="tip":
        return d.site_xpos[engine._tip],d.site_xmat[engine._tip].reshape(3,3)
    if follow.startswith("object:"):
        body=engine._objects[follow[7:]]
    elif follow.startswith("body:"):
        body=m.body(follow[5:]).id
    else:
        raise ValueError(f"未知取景目标 {follow}")
    return d.xpos[body],d.xmat[body].reshape(3,3)


def follow_center(replay,follow):
    """当前回放姿态中目标原点的世界坐标（米）。"""
    if follow=="world":
        return (0.,0.,0.)
    if follow not in follow_targets(replay):
        raise ValueError(f"归档中没有镜头的取景目标 {follow}")
    position,_=_anchor(replay,follow)
    return tuple(map(float,position))


def _number(x):
    return not isinstance(x,bool) and isinstance(x,Real) and isfinite(x)


@dataclass(frozen=True)
class Keyframe:
    time: float
    azimuth: float
    elevation: float
    distance: float
    center: tuple
    follow: str="world"
    transition: str="smooth"

    def check(self):
        if not all(_number(x) for x in (self.time,self.azimuth,self.elevation,self.distance)):
            raise ValueError("镜头时间、角度和距离须为有限数")
        if not -90<=self.elevation<=90 or self.distance<=0:
            raise ValueError("镜头仰角应在 −90° 至 +90°，距离须大于零")
        if not isinstance(self.center,(tuple,list)) or len(self.center)!=3 or not all(_number(x) for x in self.center):
            raise ValueError("镜头中心须为三个有限坐标（米）")
        if self.transition not in ("smooth","cut") or not isinstance(self.follow,str):
            raise ValueError("镜头过渡须为 smooth 或 cut，并指定取景目标")

    def world_center(self,replay):
        if self.follow=="world":
            return np.array(self.center)
        position,rotation=_anchor(replay,self.follow)
        return position+rotation@self.center


@dataclass
class ViewTrack:
    model_sha256: str
    segment: int
    keyframes: list

    @classmethod
    def create(cls,replay,segment):
        track=cls(replay.info["sha256"],segment,[])
        track.validate(replay,segment)
        return track

    def validate(self,replay,segment):
        if self.model_sha256!=replay.info["sha256"]:
            raise ValueError("镜头轨迹的模型归档 SHA-256 与当前记录不同")
        if type(self.segment) is not int or self.segment!=segment or not 0<=segment<len(replay.segments):
            raise ValueError("镜头轨迹绑定的复位段与当前记录段不同")
        bounds=replay.segments[segment]
        opts=follow_targets(replay)
        previous=None
        for key in self.keyframes:
            key.check()
            if not bounds["start"]-TIME_TOL<=key.time<=bounds["end"]+TIME_TOL:
                raise ValueError(f"镜头时刻 {key.time:g} s 超出所选记录段范围")
            if key.follow not in opts:
                raise ValueError(f"归档中没有镜头的取景目标 {key.follow}")
            if previous is not None and key.time<=previous+TIME_TOL:
                raise ValueError("镜头关键帧时间重复或未按升序排列")
            previous=key.time

    def put(self,replay,time_s,view,follow="world",transition="smooth"):
        if replay._position[0]!=self.segment or self.model_sha256!=replay.info["sha256"]:
            raise ValueError("请先定位到此镜头轨迹对应的模型及复位段")
        if follow not in follow_targets(replay):
            raise ValueError(f"归档中没有镜头的取景目标 {follow}")
        key=Keyframe(time_s,view.azimuth,view.elevation,view.distance,tuple(view.center),follow,transition)
        key.check()
        if follow!="world":
            position,rotation=_anchor(replay,follow)
            offset=rotation.T@(np.array(key.center)-position)
            key=replace(key,center=tuple(map(float,offset)))
        key=replace(key,time=float(key.time),azimuth=float(key.azimuth)%360,
                    elevation=float(key.elevation),distance=float(key.distance),
                    center=tuple(map(float,key.center)))
        stamps=[k.time for k in self.keyframes]
        index=bisect_left(stamps,time_s-TIME_TOL)
        new=self.keyframes.copy()
        if index<len(new) and abs(new[index].time-time_s)<=TIME_TOL:
            new[index]=key
        else:
            new.insert(index,key)
        candidate=ViewTrack(self.model_sha256,self.segment,new)
        candidate.validate(replay,self.segment)
        self.keyframes=new
        return index

    def remove(self,index):
        if type(index) is not int or not 0<=index<len(self.keyframes):
            raise ValueError("请选择有效的关键帧")
        self.keyframes.pop(index)

    def evaluate(self,replay,time_s,base_view):
        """调用方先 seek 实际显示的 qpos，本函数逐帧解析所有跟随锚点且不会步进仿真。"""
        if replay._position[0]!=self.segment or self.model_sha256!=replay.info["sha256"]:
            raise ValueError("镜头轨迹未绑定到当前显示的模型和记录段")
        if not _number(time_s):
            raise ValueError("镜头时间须为有限数")
        if not self.keyframes:
            return base_view
        i=bisect_right([k.time for k in self.keyframes],time_s)-1
        left=self.keyframes[max(0,i)]
        center=left.world_center(replay)
        az,el,distance=left.azimuth,left.elevation,left.distance
        if 0<=i<len(self.keyframes)-1:
            right=self.keyframes[i+1]
            if right.transition=="smooth" and time_s>left.time:
                u=(time_s-left.time)/(right.time-left.time)
                s=u*u*(3-2*u)
                center=(1-s)*center+s*right.world_center(replay)
                arc=(right.azimuth-left.azimuth)%360
                if arc>180:
                    arc-=360
                az=(az+s*arc)%360
                el=(1-s)*el+s*right.elevation
                distance=exp((1-s)*log(distance)+s*log(right.distance))
        return replace(base_view,center=tuple(map(float,center)),azimuth=float(az),
                       elevation=float(el),distance=float(distance))

    def save(self,path):
        if not self.keyframes:
            raise ValueError("请至少添加一个镜头关键帧后再保存")
        payload=dict(schema=SCHEMA,model_sha256=self.model_sha256,segment=self.segment,
                     keyframes=[asdict(k) for k in self.keyframes])
        atomic_write(Path(path),(json.dumps(payload,ensure_ascii=False,allow_nan=False,indent=2)+"\n").encode())

    @classmethod
    def load(cls,path,replay,segment):
        try:
            data=json.loads(Path(path).read_text(encoding="utf-8-sig"))
            if not isinstance(data,dict) or data.get("schema")!=SCHEMA:
                raise ValueError("相机文件不是支持的 ArmStudio 镜头轨迹版本")
            keys=[Keyframe(**row) for row in data["keyframes"]]
            if not keys:
                raise ValueError("镜头轨迹没有关键帧")
            track=cls(data["model_sha256"],data["segment"],keys)
            track.validate(replay,segment)
            track.keyframes=[replace(k,center=tuple(k.center)) for k in keys]
            return track
        except (KeyError,TypeError,ValueError) as exc:
            raise ValueError(f"无法读取镜头轨迹 · {exc}") from exc
