"""Geometry-only display probe for held gamepad input. No polling, integration or control writes."""
from copy import copy
from dataclasses import dataclass, field
from math import ceil, cos, sin
from time import monotonic
from weakref import WeakKeyDictionary

import mujoco as mj
import numpy as np

from .collision_planning import ANGULAR_STEP, LINEAR_STEP


HORIZON = .4
STEPS = 12
WORLD_STEPS = 20  # Nominal 20 ms gamepad polling at 1× simulation speed.
_PROBES = WeakKeyDictionary()


@dataclass
class Prediction:
    target: np.ndarray
    path: list
    limited: bool
    direction: str
    request: list = field(default_factory=list)
    notes: list = field(default_factory=list)
    contact: dict | None = None

    def note(self,text):
        if text not in self.notes:
            self.notes.append(text)

    def warning(self):
        if self.contact:
            hit = self.contact
            name = {"obstacle":"预计碰撞","block":"预计碰物体","table":"预计碰桌面","self":"预计自碰"}[hit["kind"]]
            return f"{name} {hit['time']:.2f} s  ·  {' / '.join(hit['pair'])}"
        return "  ·  ".join(self.notes)


class _Probe:
    """One private position workspace per live model. Free bodies stay at the observed pose."""
    def __init__(self,engine):
        m = self.model = engine.model
        self.data = mj.MjData(m)
        self.tip = engine._tip
        self.addr = {name:j.q for name,j in engine._joints.items()}
        self.bits = {name:1<<i for i,name in enumerate(self.addr)}
        self.couplings = []
        for slave,(master,poly) in engine._coupling.items():
            self.couplings.append((self.addr[master],self.addr[slave],poly))
        # Shared ancestors cancel. Ignore resting table/object contacts and rigid groups.
        bodies = [0]*m.nbody
        for n,j in engine._joints.items():
            bodies[m.jnt_bodyid[j.index]] |= self.bits[n]
        for i in range(1,m.nbody):
            bodies[i] |= bodies[m.body_parentid[i]]
        self.groups = [bodies[b] for b in m.geom_bodyid]
        # Followers move with their master but are not rigidly fixed to it.
        for slave,(master,_) in reversed(engine._coupling.items()):
            self.bits[master] |= self.bits[slave]
        self.kinds = {m.geom(o["name"]).id:o["kind"] for o in engine.project.data["scene"]}
        self.latest = None

    def sync(self,e):
        d = self.data
        d.qpos[:] = e.data.qpos
        d.mocap_pos[:] = e.data.mocap_pos
        d.mocap_quat[:] = e.data.mocap_quat
        d.eq_active[:] = e.data.eq_active

    def pose(self,targets):
        m,d = self.model,self.data
        for name,value in targets.items():
            d.qpos[self.addr[name]] = value
        for a,b,poly in self.couplings:
            d.qpos[b] = m.qpos0[b]+np.polynomial.polynomial.polyval(d.qpos[a]-m.qpos0[a],poly)
        mj.mj_fwdPosition(m,d)
        return d.site_xpos[self.tip].copy()

    def hit(self,moving,when):
        for c in self.data.contact:
            a,b = int(c.geom1),int(c.geom2)
            if a<0 or b<0 or c.dist>0 or not ((self.groups[a]^self.groups[b]) & moving):
                continue
            kind = self.kinds.get(a,self.kinds.get(b,"self"))
            if kind not in ("self","table","block","obstacle"):
                continue
            if a in self.kinds:
                a,b = b,a
            pair = tuple(self.model.geom(g).name or f"geom{g}" for g in (a,b))
            return dict(pair=pair,pos=c.pos.tolist(),kind=kind,time=when)
        return None

    def world_copy(self,world,targets):
        # Run the very same one-step inverse solver with scratch FK, never Jog.poll().
        local = copy(world)
        known = {}
        jacobians = {}
        def position(q):
            key = q.tobytes()
            if key not in known:
                known[key] = self.pose({**targets,**dict(zip(world.names,q))})
            return known[key]
        local._pos = position
        engine = world.engine
        if not any(n in engine._coupling for n in engine.tip_chain):
            cols = [self.model.jnt_dofadr[engine._joints[n].index] for n in world.names]
            jac = np.empty((3,self.model.nv))
            def jacobian(q):
                key = q.tobytes()
                if key not in jacobians:
                    known[key] = self.pose({**targets,**dict(zip(world.names,q))})
                    mj.mj_jacSite(self.model,self.data,jac,None,self.tip)
                    jacobians[key] = jac[:,cols]*world.scale
                return jacobians[key]
            local._jacobian = jacobian
        return local


def last_warning(jog):
    probe = _PROBES.get(jog.session.engine)
    if probe and probe.latest and jog.phase=="active" and any(jog.axes.values()):
        token,stamp,axes,result = probe.latest
        if token==id(jog) and axes==jog.axes and monotonic()-stamp<.24:
            return result.warning()
    return ""


def _singular(arm,q):
    # For two parallel revolute joints sigma_min/sigma_max can be computed
    # from trace(J.T @ J) and |det(J)|. Use the same .002 cutoff as WorldJog.
    bend = arm.bend+arm.sign*(q[arm.names[1]]-arm.reference[1])
    product = arm.upper*arm.fore
    trace = arm.upper**2+2*arm.fore**2+2*product*cos(bend)
    return abs(product*sin(bend))*(1+.002**2)<=.002*trace


def forecast(jog,arm,joints,*,known=None):
    engine = jog.session.engine
    probe = _PROBES.get(engine)
    if probe is None or probe.model is not engine.model:
        probe = _PROBES[engine] = _Probe(engine)
    probe.sync(engine)
    targets = {n:j["target"] for n,j in joints.items() if j["target"] is not None}
    start = probe.pose(targets)
    axes = jog.axes if jog.phase=="active" else {}
    direction = "  ".join(f"{k} {v:+.2f}" for k,v in axes.items() if v)
    result = Prediction(start,[start],False,direction,[start])
    probe.latest = None
    if not direction:
        return result

    rates = {b.joint:b.rate*(-1 if b.inverse else 1)*axes[b.axis]
             for b in jog.bindings if axes.get(b.axis)}
    mask = 0
    resolution = {}
    for n,rate in rates.items():
        mask |= probe.bits[n]
        resolution[n] = ANGULAR_STEP if joints[n]["kind"]=="hinge" else LINEAR_STEP
    world = None
    if jog.world:
        mapping = jog.world.mapping
        v = np.asarray([axes.get(k,0.) for k in mapping.xyz])
        length = np.linalg.norm(v)
        if length:
            world = probe.world_copy(jog.world,targets)
            request = v*(mapping.speed/max(1.,length))
            assumed = {name:dict(row) for name,row in joints.items()}
            for n in world.names:
                mask |= probe.bits[n]
                resolution[n] = ANGULAR_STEP if joints[n]["kind"]=="hinge" else LINEAR_STEP
    result.contact = probe.hit(mask,0.)
    q = targets.copy()
    if not world and arm and _singular(arm,q):
        result.note("近奇异点，世界点动受限")
    steps = WORLD_STEPS if world else STEPS
    dt = HORIZON/steps
    for i in range(1,steps+1):
        t = i*dt
        prev = q.copy()
        if world:
            result.request.append(start+t*request)
            try:
                q.update(world.targets(axes,dt,assumed,jog.moving if i==1 else world.names))
            except (ValueError,ArithmeticError) as exc:
                message = str(exc)
                if "限位" in message:
                    for n in world.names:
                        for side,key in (("上限","maximum"),("下限","minimum")):
                            if abs(q[n]-joints[n][key])<1e-6:
                                result.note(n+" "+side)
                result.note(message)
                result.limited = True
                result.request.append(start+HORIZON*request)
                break
            for n in world.names:
                assumed[n]["target"] = assumed[n]["value"] = q[n]
        for n,rate in rates.items():
            j = joints[n]
            raw = targets[n]+t*rate
            q[n] = max(j["minimum"],min(raw,j["maximum"]))
            if q[n]!=raw:
                result.limited = True
                result.note(n+(" 上限" if rate>0 else " 下限"))
        if not world and arm and _singular(arm,q):
            result.note("近奇异点，世界点动受限")
        if not world and result.limited:
            if len(result.request)==1:
                result.request = result.path.copy()
            raw_q = {**targets,**{n:targets[n]+rate*t for n,rate in rates.items()}}
            result.request.append(probe.pose(raw_q))
        if result.contact is None:
            # Use up to four regular probes plus previously observed angles on this
            # command segment. Re-evaluate them on current free-body geometry.
            count = min(4,max((ceil(abs(q[n]-prev[n])/s) for n,s in resolution.items()),default=1))
            intermediate = [j/count for j in range(1,count)]
            if known and known.poses:
                extra = known.fractions(tuple(prev),tuple(prev.values()),tuple(q[n] for n in prev))
                intermediate = sorted(set(intermediate).union(extra))
            for u in intermediate:
                probe.pose({n:a+(q[n]-a)*u for n,a in prev.items()})
                result.contact = probe.hit(mask,(i-1+u)*dt)
                if result.contact:
                    break
        point = probe.pose(q)
        result.path.append(point)
        if result.contact is None:
            result.contact = probe.hit(mask,t)
    if world and not result.limited:
        # A rate bound can shorten a legal step without changing its direction.
        if np.linalg.norm(result.path[-1]-result.request[-1])>max(.00025,.04*HORIZON*np.linalg.norm(request)):
            result.limited = True
            result.note("世界点动步长或轴速受限")
    if not result.limited:
        result.request = result.path
    probe.latest = (id(jog),monotonic(),axes.copy(),result)
    return result
