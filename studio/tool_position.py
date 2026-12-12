"""Solve a world-space site position against the exact frozen model used for collision tests."""
from dataclasses import dataclass,field
from time import monotonic

import mujoco as mj
import numpy as np

from .collision_planning import Plan, plan
from .site_jacobian import SiteJacobian


@dataclass
class PositionResult:
    goal: list
    best_xyz: list
    residual: float
    names: list
    rank: int
    fixed_axes: list
    solutions: list = field(default_factory=list)
    reason: str = ""
    code: str = ""
    evaluations: int = 0
    selected: dict = field(default_factory=dict)


def world_goal(scene,coordinates,object_name=None):
    xyz=np.asarray(coordinates,dtype=float)
    if xyz.shape!=(3,) or not np.isfinite(xyz).all():
        raise ValueError("目标 XYZ 必须是三个有限坐标")
    if object_name is not None:
        if object_name not in scene.objects:
            raise ValueError(f"冻结场景中没有物体 {object_name}")
        xyz=scene.objects[object_name]+xyz
    return xyz


def solve_position(scene,xyz,tolerance=.0004,cancelled=None,deadline=None):
    """Bounded, multistart positional IK using the site Jacobian and joint coupling derivatives."""
    goal=world_goal(scene,xyz)
    if not np.isfinite(tolerance) or tolerance<=0:
        raise ValueError("末端位置容差须为正的有限数")
    m=scene.model
    start=np.array(scene.tip_start)
    joints=[scene.joints[n] for n in scene.names]
    # Derivative of each scalar coordinate with respect to the selected independent coordinates.
    # Structural influence stays valid even at a local kinematic singularity.
    differential=SiteJacobian(scene)
    moving=differential.moving
    names=[scene.names[i] for i in moving]
    scene.pose(scene.start)
    # If all influencing rotations are about world Z and all translations lie in XY, world Z is
    # invariant at every configuration. The same argument applies independently to X and Y.
    fixed=[a for a in range(3) if all(
        (abs(scene.data.xaxis[k,a])>1-1e-12 if m.jnt_type[k]==mj.mjtJoint.mjJNT_HINGE
         else abs(scene.data.xaxis[k,a])<1e-12) for k in scene.tip_joints)]
    out=PositionResult(goal.tolist(),start.tolist(),float(np.linalg.norm(goal-start)),names,0,fixed)
    span=scene.high-scene.low
    step_scale=np.minimum(span,np.array([.32 if j.kind=="hinge" else .026 for j in joints]))

    def abort():
        if cancelled and cancelled():
            out.code,out.reason="cancelled","已中止末端逆解"
        elif deadline is not None and monotonic()>=deadline:
            out.code,out.reason="budget","末端逆解达到时限"
        return bool(out.code)

    def jacobian():
        return differential.matrix()*step_scale[moving]

    out.rank=int(np.linalg.matrix_rank(jacobian(),tol=1e-9)) if moving else 0
    if abort():
        return out
    fixed_error=float(np.linalg.norm((goal-start)[fixed])) if fixed else 0.
    fixed_failure=fixed_error>tolerance
    # Minimize the other components even when a fixed-world-axis test proves the goal unreachable,
    # so the closest observed tip and the displayed residual still correspond to an actual pose.
    if not moving and out.residual>tolerance:
        out.code,out.reason="unreachable","所选关节无法改变末端位置"
        return out
    rng=np.random.default_rng(23)
    local=np.zeros(len(joints))
    local[moving]=.12*span[moving]*np.where(np.arange(len(moving))%2,-1.,1.)
    seeds=[scene.start,scene.start+local,scene.start-local]
    for _ in range(8):
        seed=scene.start.copy()
        seed[moving]=scene.low[moving]+rng.random(len(moving))*span[moving]
        seeds.append(seed)
    for seed in seeds:
        q=np.clip(seed,scene.low,scene.high)
        for _ in range(70):
            if abort():
                return out
            actual=np.asarray(scene.pose(q))
            out.evaluations+=1
            delta=goal-actual
            error=float(np.linalg.norm(delta))
            if error<out.residual:
                out.residual,out.best_xyz=error,actual.tolist()
            if error<=tolerance:
                if not any(np.linalg.norm((q-old)/span)<.035 for old in out.solutions):
                    out.solutions.append(q.copy())
                break
            if fixed_failure and error<=fixed_error+1e-7:
                break
            jac=jacobian()
            dq=jac.T@np.linalg.solve(jac@jac.T+np.eye(3)*2e-8,delta)
            if not dq.size or np.max(abs(dq))<1e-8:
                break
            dq/=max(1.,float(np.max(abs(dq))))
            direction=np.zeros(len(joints))
            direction[moving]=dq*step_scale[moving]
            for fraction in (1.,.5,.25,.125,.0625):
                trial=np.clip(q+direction*fraction,scene.low,scene.high)
                residual=np.linalg.norm(goal-scene.pose(trial))
                out.evaluations+=1
                if residual<error-1e-11:
                    q=trial
                    break
            else:
                break
        if len(out.solutions)>=4 or fixed_failure and out.residual<=fixed_error+1e-7:
            break
        if out.solutions and np.allclose(out.solutions[0],scene.start,atol=1e-10):
            break
    if out.solutions:
        out.solutions.sort(key=lambda q:np.linalg.norm((q-scene.start)/span))
        out.code,out.reason="solved","位置逆解满足容差"
    elif fixed_failure:
        axes="、".join("XYZ"[a] for a in fixed if abs(goal[a]-start[a])>1e-10)
        out.code,out.reason="unreachable",f"{axes} 为固定世界坐标，目标超出可达平面或直线"
    else:
        out.code,out.reason="ik_failed","在关节限位及求解预算内未找到满足容差的位置"
    return out


def plan_tool(scene,xyz,*,search=True,max_checks=18000,timeout=5.,cancelled=None,tolerance=.0004):
    """Try a direct path for each candidate before allocating the remaining checks to detours."""
    end=monotonic()+timeout
    ik=solve_position(scene,xyz,tolerance,cancelled,end)
    if ik.code!="solved":
        return Plan(ik.code,ik.reason,scene=scene,ik=ik)
    checks=0
    blocked=[]
    last=None
    def attempt(q,detour,allow):
        nonlocal checks
        remaining=end-monotonic()
        if allow<2 or remaining<=0:
            return Plan("budget","路径试算预算已耗尽",checks=checks,scene=scene,ik=ik)
        result=plan(scene,dict(zip(scene.names,q)),search=detour,max_checks=allow,
                    timeout=remaining,cancelled=cancelled)
        checks+=result.checks
        result.checks=checks
        result.ik=ik
        result.ik.selected=dict(zip(scene.names,q.tolist()))
        actual=scene.pose(q)
        ik.best_xyz=actual
        ik.residual=float(np.linalg.norm(np.asarray(actual)-xyz))
        return result
    for q in ik.solutions:
        last=attempt(q,False,max_checks-checks)
        if last.ok or last.code in ("start_collision","budget","cancelled"):
            return last
        if last.code=="blocked":
            blocked.append((q,last))
    if blocked:
        if not search:
            q,result=blocked[0]
            result.checks=checks
            ik.selected=dict(zip(scene.names,q.tolist()))
            ik.best_xyz=scene.pose(q)
            ik.residual=float(np.linalg.norm(np.asarray(ik.best_xyz)-xyz))
            return result
        for i,(q,_) in enumerate(blocked):
            last=attempt(q,True,(max_checks-checks)//(len(blocked)-i))
            if last.ok or last.code=="cancelled":
                return last
    return last
