"""把冻结构型图中已观察的角度插回实际将连接的关节线段。"""
import numpy as np


class ContactSamples:
    def __init__(self, names):
        self.names = tuple(names)
        self.poses = set()
        self.by_axis = None

    def add(self, frames):
        previous = len(self.poses)
        self.poses.update(tuple(f["q"]) for f in frames if f["blocked"])
        if len(self.poses) != previous:
            self.by_axis = None

    def fractions(self, names, first, last):
        """仅返回横跨已知角度的进度。调用方用自己的现场和全关节姿态重算接触。"""
        if not self.poses or not all(n in names for n in self.names):
            return ()
        cols = [names.index(n) for n in self.names]
        a, b = np.asarray(first)[cols], np.asarray(last)[cols]
        delta = b - a
        axis = int(np.argmax(abs(delta)))
        if abs(delta[axis]) < 1e-12:
            return ()
        if self.by_axis is None:
            points=np.array(list(self.poses))
            self.by_axis=[points[np.argsort(points[:,i])] for i in range(len(self.names))]
        points=self.by_axis[axis]
        lo,hi=sorted((a[axis],b[axis]))
        begin,end=np.searchsorted(points[:,axis],(lo-1e-10,hi+1e-10))
        if begin==end:
            return ()
        points=points[begin:end]
        u = (points[:, axis] - a[axis]) / delta[axis]
        aligned = np.all(abs(points - a - u[:, None] * delta) <= 1e-10, axis=1)
        return np.clip(u[aligned & (u >= -1e-10) & (u <= 1+1e-10)], 0., 1.)

    def between_samples(self, space, knots, frames):
        """复核较粗的构型折线穿过的旧采样，保留真实位置及原游标编号。"""
        if not self.poses:
            return []
        drawn={tuple(round(v,11) for v in f["q"]) for f in frames if f["blocked"]}
        extra=[]
        for a,b in zip(knots,knots[1:]):
            start,delta=np.asarray(a),np.subtract(b,a)
            for u in self.fractions(space.names,a,b):
                q=np.clip(start+u*delta,np.minimum(a,b),np.maximum(a,b))
                key=tuple(np.round(q,11))
                if key not in drawn:
                    drawn.add(key)
                    row=space.point(q)
                    if row["blocked"]:
                        extra.append(row)
        return extra
