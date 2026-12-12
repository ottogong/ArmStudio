"""冻结双转轴机构的端面位置微分，世界坐标，毫米/度。"""
import numpy as np

from .configuration_space import ConfigurationSpace
from .planar_motion import PlanarArm
from .site_jacobian import SiteJacobian


def local_mapping(space, q=None):
    """返回关节正向微转的两列世界切向量，以及工作平面内的局部可逆性。

    q 遵循 space.names 的顺序，单位 rad，也可传入具名角度。省略时取冻结角度。
    接触、驱动限位与微分的秩分别判断。参见 docs/双轴构型局部映射.md。
    """
    if not isinstance(space, ConfigurationSpace):
        raise TypeError("请传入冻结的双轴 ConfigurationSpace")
    angles = space._q(space.start if q is None else q)
    scene = space._cursor()
    # 几何基固定于快照；SiteJacobian 的工作数组与 MjData 同属当前线程。
    if not hasattr(scene, "_local_mapping_tools"):
        arm = PlanarArm.from_frozen(scene)
        elbow_index = scene.joints[arm.names[1]].index
        # 拖动预览允许的轴向近似会把微小空间倾角计入工作平面的第二个方向。
        if np.linalg.norm(np.cross(arm.normal, scene.data.xaxis[elbow_index])) > 1e-10:
            raise ValueError("两根转轴不平行，无法用固定工作平面解释局部可逆性")
        scene._local_mapping_tools = arm, SiteJacobian(scene)
    arm, jacobian = scene._local_mapping_tools
    xyz = scene.pose(angles)
    columns = jacobian.matrix() * (1000.0 * np.pi / 180.0)
    sigma = np.linalg.svd(columns, compute_uv=False)
    # 低于主值的十亿分之一时报告数值秩亏，避免将装配旋转舍入误差当作可逆。
    tolerance = float(sigma[0]) * 1e-9
    rank = int(np.count_nonzero(sigma > tolerance))
    elbow_angle = angles[space.names.index(arm.names[1])]
    bend = arm.bend + arm.sign * (elbow_angle - arm.reference[1])
    posture = "bent"
    if abs(np.sin(bend)) <= 1e-9:
        posture = "extended" if np.cos(bend) >= 0 else "folded"
    return {
        "format": "armstudio.cspace-differential/v1",
        "names": list(space.names),
        "q_rad": angles,
        "xyz_m": xyz,
        "tangent_mm_per_deg": dict(zip(space.names, columns.T.tolist())),
        "plane_normal_world": arm.normal.tolist(),
        "plane_x_world": arm.x.tolist(),
        "plane_y_world": arm.y.tolist(),
        "singular_values_mm_per_deg": sigma.tolist(),
        "rank_tolerance_mm_per_deg": tolerance,
        "rank": rank,
        "plane_invertible": rank == 2,
        "condition": float(sigma[0] / sigma[1]) if rank == 2 else None,
        "posture": posture,
    }
