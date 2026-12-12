"""双转轴构型空间。角度为弧度，末端为世界系米，查询在冻结的场景中完成。"""
from collections.abc import Mapping
from copy import copy, deepcopy
from numbers import Integral, Real
from threading import local

import mujoco as mj
import numpy as np

from .collision_planning import FrozenScene


def _stopped(cancelled):
    if cancelled is None:
        return False
    return bool(cancelled() if callable(cancelled) else cancelled.is_set())


def _count(value, name):
    if isinstance(value, bool) or not isinstance(value, Integral) or not 2 <= value <= 1_000_000:
        raise ValueError(f"{name} 必须是 2 至 1,000,000 的整数")
    return int(value)


def default_axes(engine):
    """从基座到端面取前两个主动转轴。只读现有模型，不分配动力学副本。"""
    return tuple(n for n in engine.tip_chain
                 if (axis:=engine._joints.get(n)) is not None
                 and axis.kind=="hinge" and axis.actuator is not None)[:2]


class ConfigurationSpace:
    """冻结另一些关节、自由物体和安装基座。可由多个线程同时只读查询。"""

    def __init__(self, scene):
        names = tuple(scene.names)
        if len(names) != 2 or any(scene.joints[n].kind != "hinge" for n in names):
            raise ValueError("构型空间需要选择两个不同的主动转轴")
        if any(scene.joints[n].index not in scene.tip_joints for n in names):
            raise ValueError("所选转轴须位于工具末端的运动链上")
        if not np.isfinite([scene.low,scene.high]).all() or np.any(scene.high <= scene.low):
            raise ValueError("所选转轴需要有限且非零的限位范围")
        self.names = names
        self.limits = tuple((float(lo),float(hi)) for lo,hi in zip(scene.low,scene.high))
        self.start = tuple(map(float,scene.start))
        self._scene = scene
        self._local = local()

    @classmethod
    def from_session(cls, session, names=None):
        """在现场所属线程创建快照。默认按基座至工具的顺序选择前两个主动转轴。"""
        if names is None:
            names = default_axes(session.engine)
        names = tuple(names)
        if len(names) != 2:
            raise ValueError("请选择末端运动链上的两个主动转轴")
        scene = FrozenScene(session,names)
        scene.source_model = None  # 独立查询不会做现场过期检查，也无须保留现场模型。
        return cls(scene)

    @classmethod
    def from_frozen(cls, scene):
        """保留已选择的两个变量的次序，以冻结的初态为准，不依赖上一次试算的姿态。"""
        if not isinstance(scene,FrozenScene):
            raise TypeError("需要使用 FrozenScene 创建的冻结场景")
        owned = copy(scene)
        owned.source_model = None
        owned.model = copy(scene.model)
        owned.data = mj.MjData(owned.model)
        owned.data.eq_active[:] = scene.data.eq_active
        for name in ("start_pose","start","start_mocap","addr","groups","scene_geoms","couplings","followers"):
            setattr(owned,name,deepcopy(getattr(scene,name)))
        return cls(owned)

    def _cursor(self):
        # 同一模型可共享，MuJoCo 的正解与接触检测必须使用各线程自己的 MjData。
        if not hasattr(self._local, "cursor"):
            cursor = copy(self._scene)
            cursor.data = mj.MjData(cursor.model)
            cursor.data.eq_active[:] = self._scene.data.eq_active
            cursor.data.mocap_pos[:],cursor.data.mocap_quat[:] = cursor.start_mocap
            self._local.cursor = cursor
        return self._local.cursor

    def _q(self, q):
        if isinstance(q,Mapping):
            if set(q) != set(self.names):
                raise ValueError(f"请提供 {self.names} 的两个转角")
            q = [q[n] for n in self.names]
        try:
            values = tuple(q)
        except TypeError as exc:
            raise ValueError("构型需要两个以弧度表示的转角") from exc
        if len(values) != 2:
            raise ValueError("构型需要两个以弧度表示的转角")
        result = []
        for name,v,(lo,hi) in zip(self.names,values,self.limits):
            if isinstance(v,(bool,np.bool_)) or not isinstance(v,Real) or not lo<=v<=hi:
                raise ValueError(f"{name} 的转角必须在 [{lo:g}, {hi:g}] rad 内")
            result.append(float(v))
        return result

    @staticmethod
    def _sample(scene, q):
        xyz = scene.pose(q)
        hits = scene.contacts(scene.data)
        for hit in hits:
            hit["pair"] = list(hit["pair"])
        limit = scene.exceeded_follower()
        return dict(q=q,xyz=xyz,contacts=hits,follower_limit=limit,blocked=bool(hits or limit))

    def point(self, q):
        """一个构型的末端正解和规划器认可的机器人接触，其他轴与场景物体固定。"""
        return self._sample(self._cursor(),self._q(q))

    def local_mapping(self, q=None):
        """用冻结场景计算两轴正转时的端面瞬时方向与大小。输入 rad，输出世界 mm/度。"""
        from .cspace_differential import local_mapping
        return local_mapping(self,q)

    def stale(self,session,*,exact=False):
        """与现场核对编译几何、约束、姿态、速度和驱动，无需保留原现场对象。"""
        return self._scene.stale(session,check_identity=False,exact=exact)

    def drive_pose(self,q):
        """完整可控姿态，图外的驱动关节取冻结时的反馈。"""
        pose={n:float(self._scene.start_pose[j.q]) for n,j in self._scene.joints.items() if j.actuator is not None}
        pose.update(zip(self.names,self._q(q)))
        return pose

    def line_samples(self, start, end, samples=81, cancelled=None):
        """返回总点数和逐点迭代器。流式调用方可边计算边写出结果。"""
        count = _count(samples,"直线采样数")
        if count > 100_000:
            raise ValueError("单段最多取 100,000 个完整姿态样本")
        a,b = self._q(start),self._q(end)
        def points():
            scene = self._cursor()
            for i in range(count):
                if _stopped(cancelled):
                    return
                u = i/(count-1)
                q = b.copy() if i==count-1 else [x+(y-x)*u for x,y in zip(a,b)]
                yield self._sample(scene,q)
        return count,points()

    def line(self, start, end, samples=81, cancelled=None):
        """按构型直线等分，含两个端点。结果的间隔表示配置比例。"""
        count,points = self.line_samples(start,end,samples,cancelled)
        rows = list(points)
        done = len(rows)==count
        return dict(names=list(self.names),samples=rows,completed=len(rows),total=count,complete=done,cancelled=not done)

    def grid(self, nx=61, ny=61, cancelled=None):
        """含限位端点，行对应第二轴。-1 未采样、0 自由、1 机器人接触、2 从动关节超限。"""
        nx,ny = _count(nx,"第一轴采样数"),_count(ny,"第二轴采样数")
        total = nx*ny
        if total > 1_000_000:
            raise ValueError("单张构型网格最多取 1,000,000 个采样点")
        a = np.linspace(*self.limits[0],nx).tolist()
        b = np.linspace(*self.limits[1],ny).tolist()
        values = [[-1]*nx for _ in range(ny)]
        scene = self._cursor()
        checked = 0
        for j,y in enumerate(b):
            for i,x in enumerate(a):
                if _stopped(cancelled):
                    return dict(names=list(self.names),j1_axis=a,j2_axis=b,values=values,checked=checked,
                                total=total,complete=False,cancelled=True)
                scene.pose((x,y))
                if scene.contacts(scene.data):
                    values[j][i] = 1
                elif scene.exceeded_follower():
                    values[j][i] = 2
                else:
                    values[j][i] = 0
                checked += 1
        return dict(names=list(self.names),j1_axis=a,j2_axis=b,values=values,checked=checked,
                    total=total,complete=True,cancelled=False)
