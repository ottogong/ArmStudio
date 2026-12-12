"""用真实 V2、参数化试排与专用逆解边界夹具核对双空间路径，全程禁用 Qt/渲染。"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from math import atan2, cos, radians, sin, sqrt
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch
import xml.etree.ElementTree as ET

import mujoco as mj
import numpy as np

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
from studio.example_workspace import copy_template
from studio.headless import freeze, open_project
from studio.path_correspondence import compare_paths
from studio.scene import make_object
from studio.v2_layout import Layout, save_variant


def inputs(session):
    d = session.engine.data
    return (session.command_timestamp, d.time, d.qpos.tobytes(), d.qvel.tobytes(), d.ctrl.tobytes())


def arc_or_line(project, upper):
    a, b = np.radians([-35, 80]), np.radians([55, 80])
    with open_project(project.root) as session:
        baseline = inputs(session)
        space = freeze(session)
        reversed_axes = freeze(session, ["J2", "J1"])
        report = compare_paths(space, a, b, 91)
        reverse = compare_paths(reversed_axes, a[::-1], b[::-1], 91)
        assert inputs(session) == baseline and session.engine._renderer is None
    # One read-only snapshot continues to work from worker threads after the live session closes.
    with ThreadPoolExecutor(2) as pool:
        work = [pool.submit(compare_paths, space, a, b, 91) for _ in range(2)]
        assert all(f.result() == report for f in work)
    xyz = {}
    for kind in ("joint", "cartesian"):
        assert report[kind]["ok"] and report[kind]["complete"], report[kind]["failure"]
        rows = report[kind]["samples"]
        assert len(rows) == 91
        np.testing.assert_allclose([r["q"] for r in rows],
                                   [r["q"][::-1] for r in reverse[kind]["samples"]], atol=1e-12)
        xyz[kind] = np.array([row["xyz"] for row in rows])
        np.testing.assert_allclose(xyz[kind], [r["xyz"] for r in reverse[kind]["samples"]], atol=1e-12)
        np.testing.assert_allclose(rows[0]["q"], a, atol=1e-12)
        np.testing.assert_allclose(rows[-1]["q"], b, atol=1e-12)
    ideal = np.linspace(xyz["joint"][0], xyz["joint"][-1], 91)
    straight_error = np.linalg.norm(xyz["cartesian"] - ideal, axis=1).max()
    radius = sqrt(upper**2 + .25**2 + 2 * upper * .25 * cos(a[1]))
    sag = np.linalg.norm(xyz["joint"][45] - ideal[45])
    np.testing.assert_allclose(sag, radius * (1 - cos(radians(45))), rtol=0, atol=1e-10)
    assert straight_error < 2e-10
    # At the middle of the chord the elbow must bend farther; derive it with the cosine rule.
    radius_mid = radius * cos(radians(45))
    expected_elbow = np.arccos((radius_mid**2 - upper**2 - .25**2) / (2 * upper * .25))
    measured = report["cartesian"]["samples"][45]["q"][1]
    assert abs(measured - expected_elbow) < 1e-10
    return dict(upper_mm=1000 * upper, radius_mm=1000 * radius, arc_chord_midpoint_gap_mm=1000 * sag,
                straight_error_mm=1000 * straight_error, joint_mid_deg=[10., 80.],
                cartesian_mid_deg=np.degrees(report["cartesian"]["samples"][45]["q"]).tolist(),
                reverse_axis_order_and_concurrent_reads=True)


def edge_fixture(folder, source):
    # Only this temporary model has both elbow branches, multiple shoulder turns
    # and a reach boundary at 180 degrees. The product's V2 retains its normal limits.
    p = copy_template(source.root, folder / "逆解边界专用夹具")
    xml = p.root / p.data["robot"]
    tree = ET.parse(xml)
    for name, bounds in (("J1", "-8 8"), ("J2", "-4 4")):
        tree.find(f".//joint[@name='{name}']").set("range", bounds)
        tree.find(f".//position[@joint='{name}']").set("ctrlrange", bounds)
    tree.write(xml, encoding="utf-8")
    p.save()
    with open_project(p.root) as s:
        space = freeze(s)
    angle = radians(90)
    mirror = [2 * atan2(.25 * sin(angle), .30 + .25 * cos(angle)), -angle]
    mirrored = compare_paths(space, [0., angle], mirror, 9)["cartesian"]
    assert mirrored["failure"]["code"] == "endpoint_branch"
    assert mirrored["reached_xyz"] and not mirrored["reached_q"] and not mirrored["complete"]
    # Neither an elbow flip nor a full turn can be introduced by a constant TCP.
    revolution = compare_paths(space, [0., angle], [2 * np.pi, angle], 9)["cartesian"]
    assert revolution["failure"]["code"] == "endpoint_branch"
    assert all(abs(row["q"][0]) < 1e-10 for row in revolution["samples"])
    ordinary = compare_paths(space, np.radians([170, -65]), np.radians([200, -80]), 51)["cartesian"]
    assert ordinary["complete"] and all(row["q"][1] < 0 for row in ordinary["samples"])
    assert np.max(np.abs(np.diff([row["q"] for row in ordinary["samples"]], axis=0))) < .04
    # Crossing the 50 mm inner circle is reported even with endpoints only.
    inner = compare_paths(space, [0., angle], [np.pi, angle], 2)["cartesian"]
    assert inner["failure"]["code"] == "unreachable" and 0 < inner["failure"]["u"] < .5, inner
    singular = compare_paths(space, [0, 0], [.3, .4], 17)["cartesian"]
    assert singular["failure"]["code"] == "singular" and len(singular["samples"]) == 1
    fixed = compare_paths(space, [0, 0], [0, 0], 3)["cartesian"]
    assert fixed["complete"] and fixed["reached_q"]
    extended = compare_paths(space, [0, angle], [.2, 0.], 3)["cartesian"]
    folded = compare_paths(space, [.1, 2.4], [.2, np.pi], 3)["cartesian"]
    assert extended["complete"] and folded["complete"]
    # The other elbow can solve the same intermediate station after the original
    # branch has reached its limit. It must not be used to fill the missing row.
    restricted = f"-4 {radians(145)}"
    tree.find(".//joint[@name='J2']").set("range", restricted)
    tree.find(".//position[@joint='J2']").set("ctrlrange", restricted)
    tree.write(xml, encoding="utf-8")
    with open_project(p.root) as s:
        alt = compare_paths(freeze(s), np.radians([-50, 140]), np.radians([95, 140]), 21)["cartesian"]
    assert alt["failure"]["code"] == "joint_limit" and alt["failure"]["other_solution"]
    assert alt["failure"]["exceeded"][0]["name"] == "J2"
    assert all(row["q"][1] > 0 for row in alt["samples"])
    follower = ET.SubElement(tree.find("worldbody"), "body", name="fixture_check", pos="0 0 1")
    ET.SubElement(follower, "joint", name="fixture_follower", type="hinge", range="-.1 .1")
    ET.SubElement(follower, "geom", type="sphere", size=".005", contype="0", conaffinity="0")
    equality = ET.SubElement(tree.getroot(), "equality")
    ET.SubElement(equality, "joint", joint1="fixture_follower", joint2="J1")
    tree.write(xml, encoding="utf-8")
    with open_project(p.root) as s:
        follower_routes = compare_paths(freeze(s), np.radians([30, 95]), np.radians([55, 95]), 41)
    for mode in ("joint", "cartesian"):
        route = follower_routes[mode]
        assert route["complete"] and route["reached_q"] and not route["ok"]
        assert route["samples"][route["first_blocked"]]["follower_limit"] == "fixture_follower"
    # Tilt the elbow axis relative to the shoulder; a planar comparison must refuse this model.
    tree.find(".//joint[@name='J2']").set("axis", "1 0 0")
    tree.write(xml, encoding="utf-8")
    with open_project(p.root) as s:
        try:
            compare_paths(freeze(s), [0., .6], [.3, .8])
        except ValueError as exc:
            assert "不平行" in str(exc)
            nonplanar = str(exc)
        else:
            raise AssertionError("非平行轴进入了双轴平面逆解")
    return dict(mirrored_endpoint=mirrored["failure"], full_turn_endpoint=revolution["failure"],
                other_valid_branch_refused=alt["failure"],
                first_follower_limit_index={m:follower_routes[m]["first_blocked"] for m in ("joint","cartesian")},
                negative_elbow_and_polar_wrap=True, singular_start=singular["failure"],
                singular_endpoints_reached=True,
                inner_hole=inner["failure"], nonplanar_rejected=nonplanar)


def cases(folder):
    source = copy_template(APP / "examples/V2_J1_J2", folder / "原装 V2")
    original = arc_or_line(source, .30)
    variant = save_variant(source, Layout(320, (25, -130, 5)), folder / "320 倾斜安装")
    variant.data["base"]["euler"] = np.radians([9., -14., 36.]).tolist()
    variant.save()
    tilted = arc_or_line(variant, .32)
    edges = edge_fixture(folder, source)
    with open_project(source.root) as s:
        space = freeze(s)
    a, b = np.radians([-51., 150.]), np.radians([117., 150.])
    limited = compare_paths(space, a, b, 2)
    failed = limited["cartesian"]
    assert limited["joint"]["complete"] and failed["failure"]["code"] == "joint_limit" and not failed["complete"]
    assert len(failed["samples"]) == 1
    # Cancel while the second route is computing, then reuse the same snapshot normally.
    ticks = 0
    def cancel():
        nonlocal ticks
        ticks += 1
        return ticks > 45
    aborted = compare_paths(space, [0., 1.], [.7, 1.], 40, cancelled=cancel)
    assert aborted["joint"]["complete"] and aborted["cartesian"]["cancelled"]
    assert not aborted["cartesian"]["ok"] and 0 < len(aborted["cartesian"]["samples"]) < 40
    assert compare_paths(space, [0., 1.], [.7, 1.], 40)["cartesian"]["complete"]

    post = make_object("arc_post", "obstacle")
    post.update(pos=[.30*cos(radians(10)), -.15 + .30*sin(radians(10)) + .244, .12],
                size=[.008, .008, .080])
    source.data["scene"].append(post)
    source.save()
    with open_project(source.root) as s:
        before = inputs(s)
        result = compare_paths(freeze(s), np.radians([-35., 80]), np.radians([55., 80]), 181)
        assert inputs(s) == before
    joint, cart = result["joint"], result["cartesian"]
    assert joint["complete"] and not joint["ok"] and cart["ok"]
    first = joint["first_blocked"]
    hit = joint["samples"][first]["contacts"][0]
    assert hit["pair"] == ["arc_post", "forearm_rail"]
    assert not any(row["blocked"] for row in joint["samples"][:first])
    return dict(v2=original, tilted_320=tilted, analytic_edge_cases=edges,
                V2_limit_with_only_two_outputs=failed["failure"],
                cancelled_cartesian_samples=len(aborted["cartesian"]["samples"]),
                physical_geometry=dict(count=181, first_joint_index=first, first_contact=hit,
                                       joint_blocked=sum(r["blocked"] for r in joint["samples"]),
                                       cartesian_blocked=sum(r["blocked"] for r in cart["samples"])),
                live_session_unchanged=True, hardware=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="ArmStudio 路径对照 ") as tmp, patch.object(
            mj, "Renderer", side_effect=AssertionError("计算接口创建了渲染器")):
        report = cases(Path(tmp))
    assert not any(n.startswith(("PyQt", "PySide")) for n in sys.modules)
    report["qt_loaded"] = False
    data = json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False)
    if args.report:
        args.report.write_text(data + "\n", encoding="utf8")
    print(data)
