"""Recorded, time-indexed joint pairs. No interpolation, MuJoCo stepping or graphics."""
from dataclasses import dataclass
import csv
from io import StringIO
import json
from pathlib import Path

import numpy as np
from .project import atomic_write


@dataclass
class RecordedInputs:
    path: Path
    names: tuple
    limits: tuple
    columns: tuple
    times: list
    poses: list
    tips: list
    offsets: list

    @classmethod
    def capture(cls,replay,segment):
        e=replay._engine
        names=tuple(n for n in e.tip_chain if e._joints[n].kind=="hinge" and
                    e._joints[n].actuator is not None)[:2]
        if len(names)!=2:
            raise ValueError("这段归档的末端运动链没有两根主动转轴。")
        s=replay._segments[segment]
        # The index is immutable after opening; each reader opens its own file.
        return cls(Path(replay._log.name),names,tuple((e._joints[n].minimum,e._joints[n].maximum) for n in names),
                   tuple(e._joints[n].q for n in names),s.times,s.poses,s.tips,s.offsets)

    def read(self,stop=None):
        if stop is not None and stop.is_set():
            raise InterruptedError("已取消读取")
        commands=np.full((len(self.times),2),np.nan)
        actual=np.empty_like(commands)
        with self.path.open("rb") as src:
            for i,offset in enumerate(self.offsets):
                if stop is not None and stop.is_set():
                    raise InterruptedError("已取消读取")
                actual[i]=[self.poses[i][col] for col in self.columns]
                src.seek(offset)
                row=json.loads(src.readline())
                if row.get("event")!="sample" or row.get("t")!=self.times[i] or row.get("qpos")!=list(self.poses[i]):
                    raise ValueError("归档在打开后已变化，请重开记录。")
                for j,n in enumerate(self.names):
                    target=(row.get("joints") or {}).get(n,{}).get("target")
                    if type(target) in (int,float) and np.isfinite(target):
                        commands[i,j]=target
        return RecordedTrace(self.names,self.limits,np.array(self.times),actual,commands,np.array(self.tips))


@dataclass
class RecordedTrace:
    names: tuple
    limits: tuple
    times: np.ndarray
    actual: np.ndarray
    commands: np.ndarray
    tips: np.ndarray

    def nearest(self,pair,time_s):
        q=np.array(pair,dtype=float)
        if q.shape!=(2,) or not np.isfinite(q).all():
            raise ValueError("请选择有限的关节角对")
        d=np.sum((self.actual-q)**2,axis=1)
        matches=np.flatnonzero(np.isclose(d,d.min(),atol=1e-15,rtol=0))
        return int(matches[np.argmin(np.abs(self.times[matches]-time_s))])

    def drawn(self,values,limit=1200):
        # Preserve original extrema and gaps without manufacturing intermediate poses.
        n=len(values)
        step=max(1,(n+max(1,limit//6)-1)//max(1,limit//6))
        valid=np.isfinite(values).all(axis=1)
        gaps=np.r_[True,np.diff(self.times)>.35]
        starts=np.flatnonzero(valid & (gaps | ~np.r_[False,valid[:-1]]))
        ends=np.flatnonzero(valid & (np.r_[gaps[1:],True] | ~np.r_[valid[1:],False]))
        points=[]
        for first,last in zip(starts,ends):
            if points:
                points.append(None)
            for beg in range(first,last+1,step):
                piece=values[beg:min(last+1,beg+step)]
                use=sorted(set([0,len(piece)-1,*np.argmin(piece,axis=0),*np.argmax(piece,axis=0)]))
                points.extend(tuple(row) for row in piece[use])
        return points

    def extent(self):
        bounds=[]
        for j in range(2):
            c=self.commands[:,j]
            values=np.r_[self.actual[:,j],c[np.isfinite(c)]]
            low,high=float(values.min()),float(values.max())
            pad=max(np.deg2rad(1.),(high-low)*.10)
            bounds.append((low-pad,high+pad))
        return tuple(bounds)

    def export(self,path):
        out=StringIO(newline="")
        w=csv.writer(out,lineterminator="\n")
        w.writerow(["t_s",*[n+"_feedback_rad" for n in self.names],*[n+"_target_rad" for n in self.names],"x_m","y_m","z_m"])
        for t,q,c,xyz in zip(self.times,self.actual,self.commands,self.tips):
            w.writerow([t,*q,*[v if np.isfinite(v) else "" for v in c],*xyz])
        atomic_write(path,out.getvalue().encode("utf-8-sig"))
