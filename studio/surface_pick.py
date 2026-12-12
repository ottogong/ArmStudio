"""从刚显示的相机与姿态获取表面点。拾取用的物理数据独立于实时时钟。"""
from dataclasses import dataclass

import mujoco as mj
import numpy as np


@dataclass(frozen=True)
class SurfacePoint:
    geom_id: int
    geom_name: str
    body_name: str
    local: tuple


class PickFrame:
    def __init__(self, model):
        self.model = model
        self.data = None
        self.pose = None

    def capture(self, engine, aspect, collision):
        cam = mj.mjv_averageCamera(*engine._renderer.scene.camera)
        self.eye = np.asarray(cam.pos,dtype=float)
        self.forward = np.asarray(cam.forward,dtype=float)
        self.up = np.asarray(cam.up,dtype=float)
        self.right = np.cross(self.forward,self.up)
        self.top, self.bottom = cam.frustum_top, cam.frustum_bottom
        self.left_right = .5*(self.top-self.bottom)*aspect
        self.center, self.near = cam.frustum_center, cam.frustum_near
        self.groups = np.array([1,1,not collision,collision,0,0],dtype=np.uint8)
        self.pose = engine.data.qpos.copy()
        self.pinions = tuple(engine._pinions.values())
        self.time = float(engine.data.time)
        self.synced = False

    def _snapshot(self):
        if self.data is None:
            self.data = mj.MjData(self.model)
        if not self.synced:
            self.data.qpos[:] = self.pose
            mj.mj_fwdPosition(self.model,self.data)
            for pinion in self.pinions:
                pinion.sync(self.data)
            self.synced = True
        return self.data

    def ray(self, x, y):
        if not 0 <= x <= 1 or not 0 <= y <= 1:
            return None
        horizontal = self.center + (2*x-1)*self.left_right
        vertical = self.top - y*(self.top-self.bottom)
        ray = self.near*self.forward + horizontal*self.right + vertical*self.up
        return ray / np.linalg.norm(ray)

    def hit(self, x, y):
        ray = self.ray(x,y)
        if ray is None:
            return None
        index = np.array([-1],dtype=np.int32)
        data = self._snapshot()
        distance = mj.mj_ray(self.model,data,self.eye,ray,self.groups,True,-1,index)
        if distance < 0:
            return None
        g = int(index[0])
        p = self.eye + distance*ray
        local = data.geom_xmat[g].reshape(3,3).T @ (p-data.geom_xpos[g])
        return SurfacePoint(g, self.model.geom(g).name or f"geom {g}",
                            self.model.body(int(self.model.geom_bodyid[g])).name, tuple(local))

    def world(self, point):
        data = self._snapshot()
        g = point.geom_id
        return data.geom_xpos[g]+data.geom_xmat[g].reshape(3,3)@point.local

    def project(self, p):
        offset = np.asarray(p)-self.eye
        depth = np.dot(offset,self.forward)
        if depth < self.near:
            return None
        horizontal = np.dot(offset,self.right)*self.near/depth
        vertical = np.dot(offset,self.up)*self.near/depth
        return (.5+(horizontal-self.center)/(2*self.left_right),
                (self.top-vertical)/(self.top-self.bottom))
