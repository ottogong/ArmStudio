"""Read-only, drawing-only copies of robot links for multiple preview tools."""
import mujoco as mj
import numpy as np

from .viewport_raster import resize_region


class GhostGeometry:
    """Share meshes only. Scene bodies, contact pairs and integration stay untouched."""

    def __init__(self, engine):
        self.engine = engine
        model = engine.model
        self.data = mj.MjData(model)
        self.perturb = mj.MjvPerturb()
        self.mask = np.zeros(model.nbody, bool)
        for joint in engine._joints.values():
            self.mask[model.jnt_bodyid[joint.index]] = True
        for body in range(1, model.nbody):
            self.mask[body] |= self.mask[model.body_parentid[body]]
        self.moving = self.mask[model.geom_bodyid]

    def prepare(self, targets):
        e, d = self.engine, self.data
        d.qpos[:] = e.data.qpos
        d.mocap_pos[:] = e.data.mocap_pos
        d.mocap_quat[:] = e.data.mocap_quat
        values = dict(targets)
        e._add_followers(values)
        for name, value in values.items():
            if name in e._joints:
                d.qpos[e._joints[name].q] = value
        mj.mj_fwdKinematics(e.model, d)
        e._sync_pinions(d)

    def is_link(self, geom):
        return (geom.objtype == mj.mjtObj.mjOBJ_GEOM and geom.objid >= 0
                and self.moving[geom.objid])

    def append(self, scene, opt, targets, rgba):
        m = self.engine.model
        if scene.maxgeom - scene.ngeom < m.ngeom:
            return False
        self.prepare(targets)
        first = scene.ngeom
        mj.mjv_addGeoms(m, self.data, opt, self.perturb, mj.mjtCatBit.mjCAT_DYNAMIC, scene)
        for g in scene.geoms[first:scene.ngeom]:
            g.segid = -1
            g.castshadow = 0
            if not self.is_link(g):
                g.rgba[3] = 0.
                continue
            g.matid = -1
            g.rgba[:] = rgba
            g.emission = .26
            g.specular = .08
        return True


class PosePreview(GhostGeometry):
    """A private camera, render context and MjData. No picking, control or step API."""

    renderer = None

    def render(self, width, height, azimuth, elevation, distance, center, layers):
        if not self.engine.render_enabled:
            raise RuntimeError("当前会话禁用三维渲染")
        if self.renderer and not resize_region(self.renderer, width, height):
            self.close()
        if not self.renderer:
            self.renderer = mj.Renderer(self.engine.model, height, width,
                                        max_geom=max(1000, self.engine.model.ngeom * 5 + 128))
        camera, opt = mj.MjvCamera(), mj.MjvOption()
        camera.azimuth, camera.elevation, camera.distance = azimuth, elevation, distance
        camera.lookat[:] = center
        opt.geomgroup[:] = [1, 1, 1, 0, 0, 0]
        opt.sitegroup[:] = 0
        self.prepare({})
        self.renderer.update_scene(self.data, camera=camera, scene_option=opt)
        scene = self.renderer.scene
        # Keep the mount and the desk, hide the current moving links even during replay.
        for geom in scene.geoms[:scene.ngeom]:
            if self.is_link(geom):
                geom.castshadow = 0
                geom.rgba[3] = 0.
        for pose, color in layers:
            if not self.append(scene, opt, pose, color):
                raise ValueError("几何数量超过三维预览上限")
        return self.renderer.render()

    def close(self):
        if self.renderer:
            self.renderer.close()
            self.renderer = None
