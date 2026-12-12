"""装配观察的显示模型、外观分组与冻结相机拾取。"""
from collections import defaultdict
from copy import copy
from hashlib import sha256
import json
from pathlib import Path
import xml.etree.ElementTree as ET

import mujoco as mj
import numpy as np

from .surface_pick import PickFrame,SurfacePoint


def source_names(engine):
    """仅将已经过原始 STL 指纹核对的名称表关联到实际已载入的网格。"""
    data = engine._recording_files
    xml = ET.fromstring(data["generated/scene.xml"])
    files = json.loads(data["generated/assets.json"])
    index_file = Path(__file__).resolve().parents[1]/"assets/assembly/parts.json"
    index = json.loads(index_file.read_text(encoding="utf8")) if index_file.is_file() else {}
    entries = {}
    for mesh in xml.findall("./asset/mesh"):
        key = files.get(mesh.get("file"))
        if key in data:
            entries[mesh.get("name")] = (Path(key).name,index.get(sha256(data[key]).hexdigest(),{}))
    return entries


def world_bounds(m,d,g):
    kind = m.geom_type[g]
    rot = d.geom_xmat[g].reshape(3,3)
    pos = d.geom_xpos[g]
    size = m.geom_size[g]
    T = mj.mjtGeom
    if kind==T.mjGEOM_MESH:
        mesh = m.geom_dataid[g]
        start = m.mesh_vertadr[mesh]
        verts = m.mesh_vert[start:start+m.mesh_vertnum[mesh]] @ rot.T + pos
        return [verts.min(axis=0),verts.max(axis=0)]
    if kind==T.mjGEOM_SPHERE:
        half = np.full(3,size[0])
    elif kind==T.mjGEOM_CAPSULE:
        half = size[0]+size[1]*abs(rot[:,2])
    elif kind==T.mjGEOM_CYLINDER:
        half = size[0]*np.sqrt(np.maximum(0,1-rot[:,2]**2))+size[1]*abs(rot[:,2])
    elif kind==T.mjGEOM_ELLIPSOID:
        half = np.linalg.norm(rot * size,axis=1)
    else:
        pos = pos + rot @ m.geom_aabb[g,:3]
        half = abs(rot) @ m.geom_aabb[g,3:]
    return [pos-half,pos+half]


class AssemblyFrame(PickFrame):
    def __init__(self,viewer):
        super().__init__(viewer.model)
        self.viewer = viewer

    def refresh(self):
        v = self.viewer
        w,h = v._size
        self.capture(v,w/h,False)
        self.pixels = self.depth = None

    @property
    def measure_allowed(self):
        return self.viewer.amount==0

    def hit(self,x,y):
        ray = self.ray(x,y)
        if ray is None:
            return None
        v = self.viewer
        ren = v._renderer
        if self.pixels is None:
            try:
                ren.enable_segmentation_rendering()
                self.pixels = ren.render()
            finally:
                ren.disable_segmentation_rendering()
        h,w = self.pixels.shape[:2]
        j,i = min(h-1,int(y*h)), min(w-1,int(x*w))
        g,obj = self.pixels[j,i]
        if obj!=mj.mjtObj.mjOBJ_GEOM or g not in v.visible:
            return None
        if self.depth is None:
            try:
                ren.enable_depth_rendering()
                self.depth = ren.render()
            finally:
                ren.disable_depth_rendering()
        z = float(self.depth[j,i])
        # Pixel centers give consistent surface anchors after zooming or camera rotation.
        direction = self.ray((i+.5)/w,(j+.5)/h)
        p = self.eye + direction*z/np.dot(direction,self.forward)
        local = v.data.geom_xmat[g].reshape(3,3).T @ (p-v.positions[g])
        return SurfacePoint(int(g),v.geom_name(g),v.model.body(v.model.geom_bodyid[g]).name,tuple(local))

    def world(self,point):
        g = point.geom_id
        return self.viewer.positions[g]+self.viewer.data.geom_xmat[g].reshape(3,3)@point.local


class AssemblyView:
    def __init__(self,live):
        self.model = m = copy(live.model)
        self.data = d = mj.MjData(m)
        d.qpos[:] = live.data.qpos
        d.mocap_pos[:] = live.data.mocap_pos
        d.mocap_quat[:] = live.data.mocap_quat
        mj.mj_forward(m,d)
        # Pinions are animated visual parts without MuJoCo DOFs. Rebuild their
        # pose on this frozen model before measuring bounds or picking surfaces.
        from .transmission import pinions
        self._pinions = pinions(m,live._joints)
        for pinion in self._pinions.values():
            pinion.sync(d)
        self.stamp = float(live.data.time)
        mount = m.body("__studio_mount").id
        robot_bodies = {mount}
        for b in range(mount+1,m.nbody):
            if int(m.body_parentid[b]) in robot_bodies:
                robot_bodies.add(b)
        self.ids = tuple(g for g in range(m.ngeom) if int(m.geom_bodyid[g]) in robot_bodies
                         and m.geom_group[g] in (0,1,2) and m.geom_rgba[g,3]>0)
        if not self.ids:
            raise ValueError("当前模型没有可观察的机器人外观几何。")
        self.by_body = defaultdict(list)
        self.mesh_info = {}
        self.bounds = np.zeros((m.ngeom,2,3))
        lookup = source_names(live)
        for g in self.ids:
            self.by_body[int(m.geom_bodyid[g])].append(g)
            self.bounds[g] = world_bounds(m,d,g)
            if m.geom_type[g]==mj.mjtGeom.mjGEOM_MESH:
                self.mesh_info[g] = lookup.get(m.mesh(m.geom_dataid[g]).name,("",{}))
        self.visible = set(self.ids)
        self.selected = set()
        self.amount,self.by_geom = 0.,False
        self.body_offsets,self.part_offsets = self._offsets()
        self.delta = np.zeros_like(d.geom_xpos)
        self.positions = d.geom_xpos.copy()
        self._renderer = self._size = None
        self.frame = AssemblyFrame(self)
        self.set_visible(self.ids)

    def geom_name(self,g):
        return self.model.geom(int(g)).name or f"几何 {g}"

    def _offsets(self):
        base = np.zeros_like(self.data.geom_xpos)
        extra = base.copy()
        rows = self.bounds[list(self.ids)]
        low,high = rows[:,0].min(axis=0),rows[:,1].max(axis=0)
        center = (high+low)*.5
        extent = max(.01,max(high-low))
        for body,ids in self.by_body.items():
            bb = self.bounds[ids]
            mid = (bb[:,0].min(axis=0)+bb[:,1].max(axis=0))*.5
            vec = mid-center
            norm = np.linalg.norm(vec)
            base[ids] = vec*(.85+.11*extent/max(.03*extent,norm))
            if len(ids)>1:
                centers = bb.mean(axis=1)
                order = np.argsort(centers[:,2],kind="stable")
                levels = np.empty(len(ids))
                levels[order] = np.linspace(-1.,1.,len(ids))
                extra[ids] = .6*(centers-mid)
                extra[ids,2] += levels * max(.22*extent,.65*np.ptp(centers[:,2]))
        return base,extra

    def set_explosion(self,amount,by_geom):
        self.amount = float(np.clip(amount,0.,1.))
        self.by_geom = bool(by_geom)
        self.delta = self.amount*(self.body_offsets + (self.part_offsets if by_geom else 0))
        self.positions = self.data.geom_xpos+self.delta

    def set_visible(self,ids):
        self.visible = set(ids)&set(self.ids)
        # 本副本只做显示。geomgroup 只筛选此处的渲染列表。
        self.model.geom_group[:] = 5
        if self.visible:
            self.model.geom_group[list(self.visible)] = 0

    def framing(self,ids=None,envelope=False):
        indices = sorted(self.visible if ids is None else ids)
        if not indices:
            return [0,0,0],[.10]*3
        bb = self.bounds[indices]
        if envelope:
            far = self.body_offsets[indices] + (self.part_offsets[indices] if self.by_geom else 0)
            low = (bb[:,0]+np.minimum(far,0)).min(axis=0)
            high = (bb[:,1]+np.maximum(far,0)).max(axis=0)
        else:
            low = (bb[:,0]+self.delta[indices]).min(axis=0)
            high = (bb[:,1]+self.delta[indices]).max(axis=0)
        return ((low+high)*.5).tolist(),(high-low).tolist()

    def render(self,width,height,azimuth,elevation,distance,lookat,collision=False,axes=True,trail=False):
        if self._size!=(width,height):
            self.close()
            self._renderer = mj.Renderer(self.model,height,width,max_geom=max(1000,self.model.ngeom+32))
            self._size = width,height
        cam,opt = mj.MjvCamera(),mj.MjvOption()
        cam.azimuth,cam.elevation,cam.distance=azimuth,elevation,distance
        cam.lookat[:]=lookat
        opt.geomgroup[:]=[1,0,0,0,0,0]
        opt.sitegroup[:]=0
        opt.tendongroup[:]=0
        self._renderer.update_scene(self.data,camera=cam,scene_option=opt)
        scene=self._renderer.scene
        for geom in scene.geoms[:scene.ngeom]:
            if geom.objtype==mj.mjtObj.mjOBJ_GEOM:
                g = geom.objid
                geom.pos[:] += self.delta[g]
                if g in self.selected:
                    geom.rgba[:] = [1.,.64,.13,1.]
                    geom.matid = -1
                    geom.emission = .14
        return self._renderer.render()

    def pick_frame(self,previous,collision):
        self.frame.refresh()
        return self.frame

    def close(self):
        if self._renderer is not None:
            self._renderer.close()
            self._renderer = self._size = None
