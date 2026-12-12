"""同一仿真时刻的坐标变换。快照可经 multiprocessing 传递，与求解器脱离。"""
from dataclasses import dataclass, field

import mujoco as mj
import numpy as np

from .instruments import camera_to_world


def frame_bindings(model, objects):
    bindings = {"world": ("world", 0)}
    # 机器人可以有与指定末端无关的分支。安装座、场景 body 与世界不作为用户连杆。
    robot = {model.body("__studio_mount").id}
    for i in range(1, model.nbody):
        if model.body_parentid[i] in robot:
            robot.add(i)
            name = model.body(i).name
            if name:
                bindings["body:" + name] = ("body", i)
    for i in range(model.nsite):
        name = model.site(i).name
        if name and model.site_bodyid[i] in robot:
            bindings["site:" + name] = ("site", i)
    for i in range(model.ncam):
        name = model.camera(i).name
        if name:
            bindings["camera:" + name] = ("camera", i)
    for name, i in objects.items():
        bindings["object:" + name] = ("body", i)
    return bindings


def _require_name(name, names):
    if not isinstance(name, str):
        raise ValueError("坐标系名称必须为字符串")
    if name not in names:
        matches = [s for s in names if ":" in s and s.partition(":")[2] == name]
        hint = "，请使用 " + " 或 ".join(matches) if matches else "，可通过 arm.frames().names 枚举名称"
        raise ValueError(f"未选取或未知的坐标系 {name!r}{hint}")
    return name


def take_snapshot(bindings, data, names):
    if names is None:
        selected = tuple(bindings)
    else:
        if isinstance(names, str):
            names = (names,)
        if not isinstance(names, (list, tuple)):
            raise ValueError("names 应为一个名称、名称列表、元组或 None")
        selected = tuple(dict.fromkeys(["world", *(_require_name(n, bindings) for n in names)]))
    transforms = []
    for name in selected:
        kind, i = bindings[name]
        if kind == "camera":
            T = camera_to_world(data, i)
        else:
            T = np.eye(4)
            if kind == "body":
                T[:3, :3], T[:3, 3] = data.xmat[i].reshape(3, 3), data.xpos[i]
            elif kind == "site":
                T[:3, :3], T[:3, 3] = data.site_xmat[i].reshape(3, 3), data.site_xpos[i]
        transforms.append(tuple(T.ravel().tolist()))
    return FrameSnapshot(float(data.time), selected, tuple(transforms))


@dataclass(frozen=True)
class FrameSnapshot:
    time: float
    names: tuple
    _world_transforms: tuple = field(repr=False)

    def __iter__(self):
        return iter(self.names)

    def _relative(self, source, target):
        a = self.names.index(_require_name(source, self.names))
        b = self.names.index(_require_name(target, self.names))
        if a == b:
            return np.eye(4)
        src = np.asarray(self._world_transforms[a]).reshape(4, 4)
        dst = np.asarray(self._world_transforms[b]).reshape(4, 4)
        result = np.eye(4)
        result[:3, :3] = dst[:3, :3].T @ src[:3, :3]
        result[:3, 3] = dst[:3, :3].T @ (src[:3, 3] - dst[:3, 3])
        return result

    def pose(self, name, reference="world"):
        """T 将 name 局部坐标的齐次列向量变换到 reference。"""
        T = self._relative(name, reference)
        quat = np.empty(4)
        mj.mju_mat2Quat(quat, T[:3, :3].ravel())
        return dict(time=self.time, frame=name, reference=reference,
                    pos=T[:3, 3].tolist(), quat=quat.tolist(), T=T.tolist())

    def _transform(self, xyz, source, target, point):
        T = self._relative(source, target)
        try:
            values = np.asarray(xyz)
        except (ValueError, TypeError) as exc:
            raise ValueError("坐标须为三个有限实数，或 N×3 实数数组") from exc
        if values.shape == (0,):
            return []
        if (values.ndim not in (1, 2) or values.shape[-1] != 3
                or values.dtype.kind not in "iuf" or not np.isfinite(values).all()):
            raise ValueError("坐标须为三个有限实数，或 N×3 实数数组")
        result = values @ T[:3, :3].T
        if point:
            result += T[:3, 3]
        return result.tolist()

    def transform_point(self, xyz, source, target="world"):
        """变换一个点或 N×3 个点，包括旋转和平移，单位 m。"""
        return self._transform(xyz, source, target, True)

    def transform_direction(self, xyz, source, target="world"):
        """仅旋转一个方向或 N×3 个方向，保留原长度。"""
        return self._transform(xyz, source, target, False)
