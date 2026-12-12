"""用独立 MuJoCo 正解的对称差商核对世界坐标切向量，不开窗口或渲染器。"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch
import xml.etree.ElementTree as ET

import mujoco as mj
import numpy as np

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
from studio.cspace_differential import local_mapping
from studio.example_workspace import copy_template
from studio.headless import freeze, open_project
from studio.scene import make_object
from studio.v2_layout import Layout, save_variant


def values(engine):
    d = engine.data
    return d.time, d.qpos.tobytes(), d.qvel.tobytes(), d.ctrl.tobytes()


def verify_at(session, space, degrees, posture, rank):
    q = np.radians(degrees)
    before = values(session.engine)
    result = local_mapping(space, q)
    assert result["q_rad"] == list(q) and result["names"] == ["J1", "J2"]
    assert result["rank"] == rank and result["plane_invertible"] == (rank == 2)
    assert result["posture"] == posture
    json.dumps(result, allow_nan=False)

    # 用现场编译模型的独立 MjData，直接扰动两个输出轴并读实际端面 site。
    # 仅读正解，核对器不调用 SiteJacobian、FrozenScene.pose 或平面解析公式。
    engine = session.engine
    data = mj.MjData(engine.model)
    index = [engine._joints[n].q for n in space.names]
    def forward(angles):
        data.qpos[:] = engine.data.qpos
        data.qpos[index] = angles
        mj.mj_kinematics(engine.model, data)
        return data.site_xpos[engine._tip].copy()
    xyz = forward(q)
    np.testing.assert_allclose(xyz, result["xyz_m"], atol=1e-13, rtol=0)
    h_deg = .001
    independent = np.column_stack([
        1000 * (forward(q + d) - forward(q - d)) / (2 * h_deg)
        for d in np.radians(h_deg) * np.eye(2)])
    tangent = np.array([result["tangent_mm_per_deg"][n] for n in space.names]).T
    error = float(np.abs(independent - tangent).max())
    assert error < 2e-8, (error, result)
    basis = np.array([result[k] for k in ("plane_x_world", "plane_y_world", "plane_normal_world")])
    np.testing.assert_allclose(basis @ basis.T, np.eye(3), atol=1e-12)
    np.testing.assert_allclose(np.cross(basis[0], basis[1]), basis[2], atol=1e-12)
    np.testing.assert_allclose(basis[2] @ tangent, 0, atol=1e-12)
    finite_degree_errors = []
    for i, delta in enumerate(np.radians(np.eye(2))):
        chord = 1000 * (forward(q + delta) - xyz)
        finite_degree_errors.append(float(np.linalg.norm(chord - tangent[:, i])))
    assert min(finite_degree_errors) > .005
    sv = result["singular_values_mm_per_deg"]
    if rank == 1:
        assert sv[1] <= result["rank_tolerance_mm_per_deg"] and result["condition"] is None
    else:
        assert sv[1] > result["rank_tolerance_mm_per_deg"] and result["condition"] >= 1
        np.testing.assert_allclose(result["condition"], np.linalg.cond(independent), rtol=2e-6)
    assert before == values(engine) and engine._renderer is None
    return dict(q_deg=list(degrees), world_xyz_m=xyz.tolist(), tangent_mm_per_deg=result["tangent_mm_per_deg"],
                central_difference_max_abs_mm_per_deg=error, actual_plus_one_deg_residual_mm=finite_degree_errors,
                singular_values_mm_per_deg=sv, condition=result["condition"], rank=rank, posture=posture)


def rejects(check, keyword):
    try:
        check()
    except ValueError as exc:
        assert keyword in str(exc), str(exc)
        return str(exc)
    raise AssertionError(f"没有报告 {keyword}")


def run(folder):
    source = copy_template(APP / "examples/V2_J1_J2", folder / "300 毫米参考")
    with open_project(source.root) as s:
        space = freeze(s)
        bent = verify_at(s, space, [15., 75.], "bent", 2)
        low = local_mapping(space, [0., space.limits[1][0]])
        high = local_mapping(space, [0., space.limits[1][1]])
        assert low["rank"] == high["rank"] == 2
        for invalid in ([0., 0.], [0., np.pi], [0., np.nan]):
            rejects(lambda: local_mapping(space, invalid), "J2")
        default = local_mapping(space)
        assert default["q_rad"] == list(space.start)
        assert local_mapping(space, dict(zip(space.names, space.start))) == default
        reverse = local_mapping(freeze(s, ["J2", "J1"]), space.start[::-1])
        assert reverse["names"] == ["J2", "J1"] and reverse["q_rad"] == list(space.start[::-1])
        assert reverse["tangent_mm_per_deg"] == default["tangent_mm_per_deg"]
        np.testing.assert_allclose(reverse["singular_values_mm_per_deg"], default["singular_values_mm_per_deg"])
        assert reverse["plane_x_world"] == default["plane_x_world"]
        np.testing.assert_allclose(np.linalg.norm(bent["tangent_mm_per_deg"]["J2"]), 250*np.pi/180, atol=1e-10)
    with ThreadPoolExecutor(2) as pool:
        outputs = pool.map(lambda _: local_mapping(space), range(6))
        assert all(x == default for x in outputs)

    variant = save_variant(source, Layout(320, (25, -130, 50)), folder / "320 毫米倾斜")
    variant.data["base"]["euler"] = np.radians([25., -13., 28.]).tolist()
    variant.save()
    with open_project(variant.root) as s:
        tilted = verify_at(s, freeze(s), [15., 75.], "bent", 2)
        assert abs(tilted["tangent_mm_per_deg"]["J2"][2]) > .1
        a = np.radians(75.)
        expected = np.sqrt(320**2 + 250**2 + 2 * 320 * 250 * np.cos(a)) * np.pi / 180
        np.testing.assert_allclose(np.linalg.norm(tilted["tangent_mm_per_deg"]["J1"]), expected, atol=1e-9)

    # 只在临时工程放宽肘限位；保留 V2 的装配姿态、裸端面与几何。
    xml = variant.root / variant.data["robot"]
    tree = ET.parse(xml)
    joint = tree.find(".//joint[@name='J2']")
    joint.set("range", "-3.3 3.3")
    tree.find(".//position[@joint='J2']").set("ctrlrange", "-3.3 3.3")
    tree.write(xml, encoding="utf-8")
    with open_project(variant.root) as s:
        space = freeze(s)
        extended = verify_at(s, space, [37., 0.], "extended", 1)
        folded = verify_at(s, space, [37., 180.], "folded", 1)
        near = verify_at(s, space, [37., .1], "bent", 2)
        assert near["condition"] > 2000
        for a, length in ((extended, 570), (folded, 70)):
            np.testing.assert_allclose(np.linalg.norm(a["tangent_mm_per_deg"]["J1"]), length*np.pi/180,
                                       atol=1e-9)
    nonparallel = {}
    for axis in ("1 0 0", "0.0001 0 1"):
        joint.set("axis", axis)
        tree.write(xml, encoding="utf-8")
        with open_project(variant.root) as s:
            nonparallel[axis] = rejects(lambda: local_mapping(freeze(s)), "不平行")
    post = make_object("end_post", "obstacle")
    post.update(pos=bent["world_xyz_m"], size=[.04, .04, .12])
    source.data["scene"].append(post)
    source.save()
    with open_project(source.root) as s:
        space = freeze(s)
        q = np.radians([15., 75.])
        hit = space.point(q)
        blocked = verify_at(s, space, [15., 75.], "bent", 2)
        assert hit["blocked"] and any("end_post" in item["pair"] for item in hit["contacts"])
        assert blocked == bent
    return dict(nominal_bent=bent, nominal_limit_deg=np.degrees([low["q_rad"][1], high["q_rad"][1]]).tolist(),
                nominal_limit_ranks=[low["rank"], high["rank"]], tilted_320_bent=tilted,
                fixture_only_tilted_320=dict(extended=extended, folded=folded, near_extended=near),
                colliding_bent_pair=hit["contacts"][0]["pair"], colliding_bent_rank=blocked["rank"],
                nonparallel_errors=nonparallel, reversed_axes=True, concurrent_after_close=True,
                simulation_unchanged=True, finite_difference_half_step_deg=.001)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="ArmStudio 局部映射 ") as temp, patch.object(
            mj, "Renderer", side_effect=AssertionError("局部映射创建了渲染器")):
        report = run(Path(temp))
    assert not any(n.startswith(("PySide", "PyQt")) for n in sys.modules)
    report["qt_loaded"] = False
    content = json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2)
    if args.report:
        args.report.write_text(content + "\n", encoding="utf-8")
    print(content)
