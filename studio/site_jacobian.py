"""Map a compiled MuJoCo site's differential to the frozen scene's independent joints."""
import mujoco as mj
import numpy as np


class SiteJacobian:
    def __init__(self, scene, *, orientation=False):
        self.scene = scene
        m = scene.model
        self.joints = [scene.joints[name] for name in scene.names]
        self.owner = {j.q: i for i, j in enumerate(self.joints)}
        q_to_dof = {int(m.jnt_qposadr[j]): int(m.jnt_dofadr[j]) for j in range(m.njnt)}
        self.derived = []
        for src, dst, poly, _ in scene.couplings:
            self.owner[dst] = self.owner[src]
            self.derived.append((src, dst, np.polynomial.polynomial.polyder(poly), q_to_dof[dst]))
        self.moving = sorted({self.owner[int(m.jnt_qposadr[k])] for k in scene.tip_joints})
        self.source_dofs = [m.jnt_dofadr[j.index] for j in self.joints]
        self.linear = np.empty((3, m.nv))
        self.angular = np.empty_like(self.linear) if orientation else None

    def matrix(self):
        scene = self.scene
        mj.mj_jacSite(scene.model, scene.data, self.linear, self.angular, scene.tip)
        raw = self.linear if self.angular is None else np.vstack((self.linear, self.angular))
        jac = raw[:, self.source_dofs].copy()
        factors = {j.q: 1. for j in self.joints}
        for src, dst, derivative, dof in self.derived:
            x = scene.data.qpos[src] - scene.model.qpos0[src]
            factors[dst] = factors[src] * np.polynomial.polynomial.polyval(x, derivative)
            jac[:, self.owner[dst]] += raw[:, dof] * factors[dst]
        return jac[:, self.moving]
