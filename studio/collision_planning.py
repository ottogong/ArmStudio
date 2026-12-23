"""Joint-space collision checking against a frozen MuJoCo scene. SI units throughout."""
from copy import copy
from dataclasses import dataclass, field
from hashlib import sha256
from itertools import product
from math import ceil, isfinite, radians
from time import monotonic

import mujoco as mj
import numpy as np


KIND_LABEL={"table":"桌面接触","obstacle":"障碍物接触","block":"自由物体接触","self":"机械臂自碰",
            "dead_zone":"自定义死区限制"}
ANGULAR_STEP=radians(1.5)
LINEAR_STEP=.0015


def _fingerprint(model):
    buf=np.empty(mj.mj_sizeModel(model),dtype=np.uint8)
    mj.mj_saveModel(model,buffer=buf)
    return sha256(buf).digest()


@dataclass
class Plan:
    code: str
    message: str
    checks: int = 0
    nodes: int = 0
    points: list = field(default_factory=list)
    trace: list = field(default_factory=list)
    direct: list = field(default_factory=list)
    hits: list = field(default_factory=list)
    scene: object = field(default=None,repr=False)
    ik: object = field(default=None,repr=False)
    pose_goal: tuple | None = field(default=None,repr=False)
    joint_goal: dict = field(default_factory=dict)

    @property
    def ok(self):
        return self.code in ("direct","detour")

    def straight_knots(self):
        """Return the original goal, even when the TCP trace stopped at a collision."""
        if self.scene is None or not self.joint_goal:
            return []
        if self.code not in ("direct","start_collision","goal_collision") and not (self.direct and self.hits):
            return []  # e.g. interrupted before deciding whether the direct segment is blocked
        rows=[dict(zip(self.scene.names,self.scene.start)),self.joint_goal]
        if self.direct and self.hits:
            # This hit precedes RRT exploration. Include its exact configuration
            # so a different display sampling density still shows a thin obstacle.
            witness=dict(zip(self.scene.names,self.hits[0]['q']))
            if witness not in rows:
                rows.insert(1,witness)
        return rows


class FrozenScene:
    def __init__(self,session,names=None):
        e=session.engine
        self.source_model=e.model
        self.model=m=copy(e.model)
        self.fingerprint=_fingerprint(e.model)
        self.data=mj.MjData(m)
        live=e.data
        self.start_pose=live.qpos.copy()
        self.start_ctrl=live.ctrl.copy()
        self.start_vel=live.qvel.copy()
        self.start_mocap=(live.mocap_pos.copy(),live.mocap_quat.copy())
        self.data.mocap_pos[:],self.data.mocap_quat[:]=self.start_mocap
        self.data.eq_active[:]=live.eq_active
        self.tip=e._tip
        self.joints=dict(e._joints)
        self.dead_zone = getattr(e, "dead_zone", None)
        if self.dead_zone is not None:
            from .planar_motion import PlanarArm
            self.zone_arm = PlanarArm(e)
            self.zone_addr = [self.joints[n].q for n in self.dead_zone.names]
        active=[k for k,j in self.joints.items() if j.actuator is not None]
        self.names=list(active if names is None else names)
        if not self.names or len(set(self.names))!=len(self.names) or set(self.names)-set(active):
            raise ValueError("请选择至少一个具名主动关节，名称必须唯一")
        js=[self.joints[n] for n in self.names]
        self.addr=[j.q for j in js]
        self.low=np.array([j.minimum for j in js])
        self.high=np.array([j.maximum for j in js])
        self.start=self.start_pose[self.addr]
        self.res=np.array([ANGULAR_STEP if j.kind=="hinge" else LINEAR_STEP for j in js])
        self.speed=np.array([.45 if j.kind=="hinge" else .035 for j in js])
        scene_kinds={o["name"]:o["kind"] for o in e.project.data["scene"]}
        self.scene_geoms={m.geom(k).id:kind for k,kind in scene_kinds.items()}
        self.couplings=[]
        self.followers=[]
        influenced={j.index for j in js}
        dependencies={}
        for i in range(m.neq):
            if not self.data.eq_active[i]:
                continue
            if m.eq_type[i]!=mj.mjtEq.mjEQ_JOINT:
                raise ValueError("当前试算支持独立关节及关节多项式联动；此模型含其他活动约束")
            dst,src=int(m.eq_obj1id[i]),int(m.eq_obj2id[i])
            if dst in influenced or dst in dependencies:
                raise ValueError("活动约束的从关节不能作为独立规划变量或具有多个主关节")
            dependencies[dst]=(src,m.eq_data[i,:5].copy())
        while dependencies:
            ready=[dst for dst,(src,_) in dependencies.items() if src not in dependencies]
            if not ready:
                raise ValueError("关节联动中存在循环约束")
            for dst in ready:
                src,poly=dependencies.pop(dst)
                if src not in influenced:
                    continue
                a,b=m.jnt_qposadr[src],m.jnt_qposadr[dst]
                self.couplings.append((a,b,poly,np.polynomial.polynomial.polyval(self.start_pose[a]-m.qpos0[a],poly)))
                if m.jnt_limited[dst]:
                    self.followers.append((m.joint(dst).name,b,*m.jnt_range[dst]))
                influenced.add(dst)
        # A shared active-ancestor sequence means these geometries stay rigid relative to each other.
        body_groups=[() for _ in range(m.nbody)]
        for b in range(1,m.nbody):
            j0=m.body_jntadr[b]
            body_groups[b]=body_groups[m.body_parentid[b]]+tuple(j for j in range(j0,j0+m.body_jntnum[b]) if j in influenced)
        self.groups=[body_groups[b] for b in m.geom_bodyid]
        self.tip_joints=body_groups[m.site_bodyid[self.tip]]
        self.tip_start=self.pose(self.start)
        self.tip_start_quat=np.empty(4)
        mj.mju_mat2Quat(self.tip_start_quat,self.data.site_xmat[self.tip])
        self.objects={m.geom(g).name:self.data.geom_xpos[g].copy() for g in self.scene_geoms}
        self.boxes=[]
        signs=np.array(list(product((-1,1),repeat=3)))
        for geom,kind in self.scene_geoms.items():
            if kind not in ("obstacle","block","table"):
                continue
            corners=self.data.geom_xpos[geom]+(signs*m.geom_size[geom])@self.data.geom_xmat[geom].reshape(3,3).T
            self.boxes.append((kind,m.geom(geom).name,corners.tolist()))

    def pose(self,q):
        self.data.qpos[:]=self.start_pose
        self.data.qpos[self.addr]=q
        for src,dst,poly,initial in self.couplings:
            x=self.data.qpos[src]-self.model.qpos0[src]
            self.data.qpos[dst]=self.start_pose[dst]+np.polynomial.polynomial.polyval(x,poly)-initial
        mj.mj_fwdPosition(self.model,self.data)
        return self.data.site_xpos[self.tip].tolist()

    def contacts(self,data):
        hits={}
        for c in data.contact:
            a,b=int(c.geom1),int(c.geom2)
            if a<0 or b<0 or c.dist>0 or self.groups[a]==self.groups[b]:
                continue
            kind=self.scene_geoms.get(a,self.scene_geoms.get(b,"self"))
            if kind not in KIND_LABEL:
                continue
            pair=tuple(sorted(self.model.geom(g).name or f"geom{g}" for g in (a,b)))
            if pair not in hits or c.dist<hits[pair]["distance"]:
                hits[pair]=dict(kind=kind,pair=pair,distance=float(c.dist),pos=c.pos.tolist())
        # 规划约束和物理接触分开记录。死区既不生成碰撞体，也不改变 data.contact。
        if self.dead_zone is not None:
            tip = data.site_xpos[self.tip]
            reason = self.dead_zone.hit(tip, data.qpos[self.zone_addr])
            if reason:
                pair = ("末端", reason)
                hits[pair] = dict(kind="dead_zone", pair=pair, distance=0., pos=tip.tolist())
        return list(hits.values())

    def exceeded_follower(self):
        return next((name for name,addr,lo,hi in self.followers
                     if not lo-1e-8<=self.data.qpos[addr]<=hi+1e-8),"")

    def stale(self,session,*,check_identity=True,exact=False):
        e=session.engine
        if self.dead_zone != getattr(e, "dead_zone", None):
            return "自定义死区已变化，请重新试算"
        if (check_identity and self.source_model is not e.model) or self.fingerprint!=_fingerprint(e.model):
            return "仿真模型或场景几何已变化，请重新试算"
        live=e.data
        if not np.array_equal(live.eq_active,self.data.eq_active):
            return "活动约束已变化，请重新试算"
        def same(a,b,tol):
            return np.array_equal(a,b) if exact else np.allclose(a,b,atol=tol,rtol=0)
        if (not same(live.qpos,self.start_pose,1e-7)
            or any(not same(a,b,1e-7) for a,b in zip((live.mocap_pos,live.mocap_quat),self.start_mocap))):
            return "关节起态或场景物体姿态已变化，请重新试算"
        if not same(live.qvel,self.start_vel,1e-6) or not same(live.ctrl,self.start_ctrl,1e-7):
            return "速度或执行器命令已变化，请重新试算"
        return ""


class _Halt(Exception):
    def __init__(self,code,message):
        self.code,self.message=code,message


def plan(scene,targets,*,search=True,max_checks=18000,timeout=5.,seed=19,cancelled=None):
    """RRT-Connect in joint-range normalized coordinates, with discretized edge checks."""
    out=Plan("","",scene=scene)
    if set(targets)!=set(scene.names):
        raise ValueError("目标须为每个参与关节提供一个值")
    if type(max_checks) is not int or not 2<=max_checks<=2_000_000 or not isfinite(timeout) or timeout<=0:
        raise ValueError("检查预算至少为 2，时限须为正数")
    start=scene.start
    goal=np.array([float(targets[n]) for n in scene.names])
    out.joint_goal=dict(zip(scene.names,goal.tolist()))
    span=scene.high-scene.low
    deadline=monotonic()+timeout
    rng=np.random.default_rng(seed)

    def tick():
        if cancelled and cancelled():
            raise _Halt("cancelled","已中止试算")
        if out.checks>=max_checks or monotonic()>=deadline:
            raise _Halt("budget","试算预算已耗尽，未找到可用路径")

    def check(q,trace=None):
        tick()
        out.checks+=1
        tip=scene.pose(q)
        if trace is not None:
            trace.append(tip)
        limit=scene.exceeded_follower()
        contacts=scene.contacts(scene.data)
        if (contacts or limit) and len(out.hits)<96:
            out.hits.append(dict(q=q.tolist(),tip=tip,contacts=contacts,limit=limit))
        return not (contacts or limit)

    def count(a,b):
        return max(1,ceil(float(np.max(abs(b-a)/scene.res))))

    def edge(a,b,trace=None):
        n=count(a,b)
        crossing = None
        if scene.dead_zone and scene.dead_zone.radius:
            # 规划变量可以只选一个关节或逆序选择。未选中的轴沿用冻结姿态。
            arm = scene.zone_arm
            pose = scene.start_pose.copy()
            pose[scene.addr] = a
            qa = pose[scene.zone_addr[:2]]
            pose[scene.addr] = b
            qb = pose[scene.zone_addr[:2]]
            crossing = scene.dead_zone.crossing_fraction(arm, qa, qb, arm.point(qa), arm.point(qb))
        for i in range(1,n+1):
            if crossing is not None and crossing < i/n:
                if not check(a+(b-a)*crossing,trace):
                    return False
                crossing = None
            if not check(a+(b-a)*(i/n),trace):
                return False
        return True

    def chain(tree,index):
        seq=[]
        while index!=-1:
            seq.append(tree[index][0])
            index=tree[index][1]
        return seq[::-1]

    def extend(tree,target):
        distances=np.array([np.linalg.norm((q-target)/span) for q,_ in tree])
        idx=int(distances.argmin())
        a=tree[idx][0]
        d=distances[idx]
        if d<=1e-12:
            return idx,True
        q=target if d<=.18 else a+(target-a)*(.18/d)
        if not edge(a,q):
            return None,False
        tree.append((q.copy(),idx))
        out.nodes+=1
        return len(tree)-1,d<=.18

    def success(path,code,message):
        out.points=[dict(zip(scene.names,q.tolist())) for q in path]
        out.code,out.message=code,message
        return out

    try:
        for label,q,code in (("起点",start,"start_collision"),("终点",goal,"goal_collision")):
            for i,n in enumerate(scene.names):
                if not isfinite(q[i]) or not scene.low[i]<=q[i]<=scene.high[i]:
                    hinge=scene.joints[n].kind=="hinge"
                    scale,unit=(180/np.pi,"°") if hinge else (1000,"mm")
                    raise _Halt("limit",f"{label} {n} 为 {q[i]*scale:.6g} {unit}，"
                                        f"允许范围为 {scene.low[i]*scale:.6g} 至 {scene.high[i]*scale:.6g} {unit}")
            if not check(q):
                if out.hits[-1]["limit"]:
                    raise _Halt("limit",f"{label}的从动关节 {out.hits[-1]['limit']} 超出限位")
                raise _Halt(code,label+"发生"+KIND_LABEL[out.hits[-1]["contacts"][0]["kind"]])
        out.direct=[scene.pose(start)]
        if edge(start,goal,out.direct):
            out.trace=out.direct.copy()
            return success([start,goal],"direct","关节直线通过离散碰撞检查")
        if not search:
            raise _Halt("blocked","关节直线受阻，可尝试绕障搜索")
        first=[(start.copy(),-1)]
        second=[(goal.copy(),-1)]
        reverse=False
        out.nodes=2
        while True:
            tick()
            sample=scene.low+rng.random(len(start))*span
            i,_=extend(first,sample)
            if i is not None:
                target=first[i][0]
                while True:
                    j,arrived=extend(second,target)
                    if j is None:
                        break
                    if arrived:
                        route=chain(first,i)+list(reversed(chain(second,j)[:-1]))
                        if reverse:
                            route.reverse()
                        # Each search edge was checked. Shortcut only when its entire segment passes.
                        k=0
                        while k+2<len(route):
                            if edge(route[k],route[k+2]):
                                route.pop(k+1)
                            else:
                                k+=1
                        out.trace=[scene.pose(route[0])]
                        for a,b in zip(route,route[1:]):
                            if not edge(a,b,out.trace):
                                raise RuntimeError("候选路径复核出现接触")
                        return success(route,"detour","绕行路径通过逐段离散碰撞复核")
            first,second=second,first
            reverse=not reverse
    except _Halt as h:
        out.code,out.message=h.code,h.message
        return out


class CheckedExecution:
    """Drive a normal Session one fixed step at a time and observe each completed physics step."""
    def __init__(self,scene,result,session):
        if not result.ok or not result.points or result.scene is not scene:
            raise ValueError("只有已通过的路径可以执行")
        if session.status not in ("paused","stopped") or session.trajectory_active:
            raise ValueError("请先暂停当前仿真并结束其他轨迹")
        reason=scene.stale(session)
        if reason:
            raise ValueError(reason)
        self.scene,self.session=scene,session
        self.steps=0
        self.contacts=[]
        self.trace=[]
        self.done=False
        self.message=""
        self.goal=result.points[-1]
        self.goal_xyz=result.pose_goal[0] if result.pose_goal else result.ik.goal if result.ik else None
        self.goal_quat=result.pose_goal[1] if result.pose_goal else None
        self.tip_error_m=None
        self.tip_error_rad=None
        schedule=[]
        seconds=0.
        for a,b in zip(result.points,result.points[1:]):
            delta=np.array([b[n]-a[n] for n in scene.names])
            seconds+=max(.12,float(np.max(abs(delta)/scene.speed))*1.5)
            schedule.append((seconds,b))
        # Session.schedule interpolates from commanded values; explicitly anchor every actuator
        # to the captured feedback so non-planning axes do not continue chasing old targets.
        held={n:float(np.clip(scene.start_pose[j.q],j.minimum,j.maximum)) for n,j in scene.joints.items() if j.actuator is not None}
        for key,val in held.items():
            session.set_target(key,val)
        session.pause()
        self.end=session.schedule(schedule)
        self.motion=session._motion
        self.last_command=session.command_timestamp
        self.expected_time=session.clock
        self.hold_until=self.end+.25
        self.step_targets=held.copy()

    def stop(self,reason="用户中止"):
        if self.done:
            return
        if (self.session.command_timestamp==self.last_command and self.session.status!="error" and
                (self.session._motion is self.motion or self.session.status=="paused" and self.session._motion is None)):
            for n,j in self.scene.joints.items():
                if j.actuator is not None:
                    self.session.set_target(n,float(np.clip(self.session.engine.data.qpos[j.q],j.minimum,j.maximum)))
        self.message,self.done=reason,True

    def step(self):
        if self.done:
            return
        s=self.session
        if self.scene.dead_zone != s.engine.dead_zone:
            self.stop("自定义死区已变化，请重新试算")
            return
        if (s.status!="paused" or s.command_timestamp!=self.last_command
                or abs(s.clock-self.expected_time)>s.dt*.1 or (s.clock<self.end-s.dt*.1 and not s.trajectory_active)):
            self.stop("仿真控制状态已变化，路径执行已结束")
            return
        try:
            s.step()
            self.step_targets={n:float(s.engine.data.ctrl[self.scene.joints[n].actuator]) for n in self.scene.names}
            self.expected_time=s.clock
            self.steps+=1
            if self.steps==1 or self.steps%8==0:
                self.trace.append(s.engine.data.site_xpos[self.scene.tip].tolist())
            hits=self.scene.contacts(s.engine.data)
            if hits:
                self.contacts=hits
                self.stop("实际步进发现"+KIND_LABEL[hits[0]["kind"]]+" · "+" ↔ ".join(hits[0]["pair"]))
            elif s.clock>=self.hold_until:
                self.message=f"执行结束，已检查 {self.steps} 个实际物理步，运动相关接触为 0"
                if self.goal_xyz is not None:
                    self.tip_error_m=float(np.linalg.norm(s.engine.data.site_xpos[self.scene.tip]-self.goal_xyz))
                    self.message+=f" · 实际末端位置误差 {self.tip_error_m*1000:.3f} mm"
                if self.goal_quat is not None:
                    actual=s.pose()["quat"]
                    dot=np.dot(actual,self.goal_quat)
                    self.tip_error_rad=float(2*np.arccos(np.clip(abs(dot),0.,1.)))
                    self.message+=f" · 实际朝向误差 {np.degrees(self.tip_error_rad):.3f}°"
                self.done=True
        except Exception as exc:
            self.stop("仿真步进失败 · "+str(exc))
