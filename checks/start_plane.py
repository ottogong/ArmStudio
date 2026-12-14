"""检查初始工作平面的物理与显示边界，以及现有个人工程、教学模板的隔离。"""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from studio.control import Session
from studio.scene import make_object
from studio.start_plane import desktop_project


def check(profile):
    # 并行首启不得生成两个工程，也不能载入只写到一半的工程。
    with ThreadPoolExecutor(2) as executor:
        plane, other = executor.map(desktop_project, [profile, profile])
    assert plane.root == other.root == profile / "workplanes" / "工作平面"
    assert plane.data == other.data and len(plane.data["scene"]) == 1
    assert not (profile / "example-projects").exists()
    table, = plane.data["scene"]
    assert table["kind"] == "table" and table["workplane_grid"] is True
    assert table["pos"][2] + table["size"][2] / 2 == 0
    session = Session(plane)
    try:
        engine = session.engine
        assert not session.joints() and engine.model.ngeom == 1
        assert set(session.state()["objects"]) == {"table"}
        center, size = engine.framing()
        np.testing.assert_allclose(center, table["pos"])
        np.testing.assert_allclose(size, [.8, .6, .02])
        lines = []
        engine._draw_workplane(lambda start, end, *_: lines.append((start, end)))
        assert len(lines) == 17 + 13
        np.testing.assert_allclose(np.diff([start[0] for start, _ in lines[:17]]), .05)
        session.step()
        assert session.clock > 0
    finally:
        session.close()

    # 已保存的工作平面可以继续编辑，教学台架仍能独立使用。
    plane.data["scene"].append(make_object("my_block", "block"))
    plane.save()
    assert desktop_project(profile).data == plane.data
    template = ROOT / "examples" / "bench" / "project.json"
    original = template.read_bytes()
    bench = desktop_project(profile, template)
    assert bench.root == profile / "example-projects" / "bench"
    demo = Session(bench)
    try:
        assert demo.joints() and demo.engine._workplane is None
        assert "cube" in demo.state()["objects"] and template.read_bytes() == original
    finally:
        demo.close()
    assert desktop_project(profile, plane.root).data == plane.data
    print("工作平面、渲染网格、并行首启、个人修改与台架隔离通过")


if __name__ == "__main__":
    with TemporaryDirectory() as folder:
        check(Path(folder).resolve())
