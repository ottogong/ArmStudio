"""读取关节驱动的求解结果，按各物理步的终点输出和实际位移累计机械功。"""
from math import isclose


def _edge(value, limits):
    if limits is not None:
        if isclose(value,limits[0],rel_tol=1e-9,abs_tol=1e-12):
            return "lower"
        if isclose(value,limits[1],rel_tol=1e-9,abs_tol=1e-12):
            return "upper"
    return None


class DriveMeter:
    def __init__(self, model, data, joint):
        self.data = data
        self.q = joint.q
        self.v = model.jnt_dofadr[joint.index]
        self.a = joint.actuator
        self.unit = "N·m" if joint.kind=="hinge" else "N"
        self.dt = model.opt.timestep
        self.act_limits = (tuple(map(float,model.actuator_forcerange[self.a]))
                           if model.actuator_forcelimited[self.a] else None)
        self.joint_limits = (tuple(map(float,model.jnt_actfrcrange[joint.index]))
                             if model.jnt_actfrclimited[joint.index] else None)

    def reset(self):
        self.previous_q = float(self.data.qpos[self.q])
        self.work_positive = self.work_negative = self.limit_seconds = self.peak_effort = 0.
        self.act_edge = self.joint_edge = None
        self._read()

    def _read(self):
        self.raw = float(self.data.actuator_force[self.a])
        self.effort = float(self.data.qfrc_actuator[self.v])
        self.act_edge = _edge(self.raw,self.act_limits)
        self.joint_edge = _edge(self.effort,self.joint_limits)
        self.peak_effort = max(self.peak_effort,abs(self.effort))

    def sample(self):
        self._read()
        q = float(self.data.qpos[self.q])
        work = self.effort*(q-self.previous_q)
        self.previous_q = q
        if work >= 0:
            self.work_positive += work
        else:
            self.work_negative += work
        if self.act_edge or self.joint_edge:
            self.limit_seconds += self.dt

    def restore(self,other):
        self.previous_q=other.previous_q
        self.work_positive,self.work_negative=other.work_positive,other.work_negative
        self.limit_seconds,self.peak_effort=other.limit_seconds,other.peak_effort
        self._read()

    def state(self, velocity):
        return dict(unit=self.unit, actuator_effort=self.raw, joint_effort=self.effort,
                    actuator_limits=list(self.act_limits) if self.act_limits is not None else None,
                    joint_limits=list(self.joint_limits) if self.joint_limits is not None else None,
                    actuator_edge=self.act_edge, joint_edge=self.joint_edge,
                    power_w=self.effort*velocity, positive_work_j=self.work_positive,
                    negative_work_j=self.work_negative, peak_abs_effort=self.peak_effort,
                    limit_seconds=self.limit_seconds)
