"""离线验证三色方块的工作台同步，所有保存均只在临时副本。"""
from contextlib import contextmanager
from copy import deepcopy
from math import radians
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import numpy as np
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from studio.block_sync import apply_blocks, undo_blocks
from studio.desk_frame import save_edge
from studio.collision_planning import FrozenScene
from studio.project import Project
from studio.recent_projects import RecentProjects
from studio.scene import make_object
from studio.ui import MainWindow


RED = dict(id=1, color="R", x_mm=121, y_mm=110., theta_deg=20)
BLUE = dict(id=2, color="B", x_mm=-40., y_mm=115, theta_deg=-35)
GREEN = dict(id=4, color="G", x_mm=60, y_mm=120, theta_deg=90)


@contextmanager
def desk(project, folder):
    w = MainWindow(project, recent=RecentProjects(folder / "settings.json"))
    w.setAttribute(C.Qt.WidgetAttribute.WA_DontShowOnScreen)
    w.show()
    try:
        w.viewport.azimuth, w.viewport.elevation, w.viewport.distance = 222., -68., 1.13
        w.viewport.center = [.091, -.034, .04]
        yield w
    finally:
        w.close()
        W.QApplication.processEvents()


def reject(w, rows, error=ValueError):
    project, session = w.project, w.session
    before = deepcopy(project.data)
    try:
        apply_blocks(w, rows)
    except error:
        assert w.session is session and w.project is project and project.data == before
    else:
        raise AssertionError(f"应拒绝 {rows}")


def exercise(folder):
    source = Project.open(ROOT / "examples/bench")
    user = make_object("R1", "block")
    user.update(pos=[-.11, -.06, .025], rgba=[.9, .065, .04, 1])
    source.data["scene"].append(user)
    p = source.save_as(folder / "bench")
    manifest = p.root / "project.json"
    original = manifest.read_bytes()
    with desk(p, folder) as w:
        for bad in ([], [None], [RED, dict(BLUE, id=1)], [dict(RED, id=True)], [dict(RED, id=1.)],
                    [dict(RED, color="yellow")], [dict(RED, x_mm=None)], [dict(RED, x_mm=False)],
                    [dict(RED, x_mm=1e99)], [dict(RED, y_mm=float("inf"))], [dict(RED, theta_deg=float("nan"))]):
            reject(w, bad)
        w.session.start()
        reject(w, [RED], RuntimeError)
        w.session.pause()
        w.session.schedule([(.1, {"shoulder": .1})])
        reject(w, [RED], RuntimeError)
        w.session.stop()
        w.select_node("scene", "R1")
        edit = w.fields.widgets["pos"]
        old = edit.text()
        edit.setText("0 0 .025")
        reject(w, [RED], RuntimeError)
        edit.setText(old)
        w.session.set_target("shoulder", .12)
        for _ in range(12):
            w.session.step()
        d = w.session.engine.data
        q, v, u = d.qpos.copy(), d.qvel.copy(), d.ctrl.copy()
        clock, view = w.session.clock, w.viewport.tools.snapshot()
        assert apply_blocks(w, [dict(RED, mass=999., name="table"), BLUE]) == 2
        assert w.selected == ("scene", "R1") and ("scene", "P3_R1") in w.nodes
        assert w.viewport.tools.snapshot() == view and w.session.clock == clock
        assert w.session.status == "stopped"
        d = w.session.engine.data
        np.testing.assert_array_equal(q, d.qpos[:len(q)])
        np.testing.assert_array_equal(v, d.qvel[:len(v)])
        np.testing.assert_array_equal(u, d.ctrl)
        scene = w.project.data["scene"]
        assert scene[:-2] == p.data["scene"] and user in scene
        cube = scene[-2]
        assert cube["name"] == "P3_R1" and cube["pos"] == [.121, .11, .025]
        assert cube["euler"][2] == radians(20) and cube["size"] == [.05] * 3 and cube["mass"] == .07
        frozen = FrozenScene(w.session)
        assert frozen.scene_geoms[frozen.model.geom("P3_R1").id] == "block"
        np.testing.assert_allclose(frozen.objects["P3_R1"], cube["pos"])
        assert w._saved_project_data == p.data and w.isWindowModified()
        assert manifest.read_bytes() == original
        first = deepcopy(scene)
        assert apply_blocks(w, [GREEN]) == 1
        assert w.project.data["scene"][:-1] == p.data["scene"]
        assert set(w.session.state()["objects"]) == {"table", "cube", "goal", "R1", "G4"}
        w._block_sync_action.trigger()
        assert w.project.data["scene"] == first and not w._block_sync_action.isEnabled()
        assert w.viewport.tools.snapshot() == view and manifest.read_bytes() == original
        w.findChild(G.QAction, "action_save").trigger()
        assert not w.isWindowModified() and Project.open(p.root).data["scene"] == first
    with desk(Project.open(p.root), folder) as w:
        assert apply_blocks(w, [GREEN]) == 1
        assert w.project.data["scene"][:-1] == p.data["scene"]
        undo_blocks(w)
        assert w.project.data["scene"] == first and not w.isWindowModified()
        save_edge(w.project, "7-10")
        assert apply_blocks(w, [BLUE]) == 1
        cube = w.project.data["scene"][-1]
        assert cube["pos"] == [.04, .185, .025] and cube["euler"][2] == radians(-35)
        undo_blocks(w)
        assert apply_blocks(w, [BLUE], presented_edge="7-10") == 1
        assert w.project.data["scene"][-1]["pos"] == [-.04, .115, .025]
        undo_blocks(w)
        try:
            apply_blocks(w, [BLUE], presented_edge="8-9")
        except ValueError:
            assert w.project.data["scene"] == first
        else:
            raise AssertionError("旧方向的预览不能按新朝向冻结")
        save_edge(w.project, "8-9")
        apply_blocks(w, [BLUE])
        w.project.data["scene"][-1]["mass"] = .19
        try:
            undo_blocks(w)
        except RuntimeError:
            assert w.project.data["scene"][-1]["mass"] == .19
        else:
            raise AssertionError("不应覆盖后续场景编辑")


def legacy(folder):
    source = Project.open(ROOT / "examples/vision_table")
    source.data.update(name="Pocket 3 · USB 实拍桌面",
                       physics_source="USB 实拍，8、9 号中点为名义原点。方块边长按 50 mm，"
                                      "质量、摩擦和相机为仿真假设。未验证实物 J1 外参、接触和位置精度。")
    old, user = make_object("R7", "block"), make_object("B8", "block")
    old.update(pos=[-.09, -.04, .025], rgba=[.9, .065, .04, 1])
    user.update(pos=[.08, .04, .025], rgba=[.04, .2, .94, 1], mass=.12)
    source.data["scene"] = [o for o in source.data["scene"] if o["kind"] == "table"] + [old, user]
    p = source.save_as(folder / "legacy")
    with desk(p, folder) as w:
        w.session.step()
        before = w.session.state()["objects"]
        assert apply_blocks(w, [BLUE, RED]) == 2
        now = w.session.state()["objects"]
        assert "R7" not in now and now["B8"] == before["B8"] and user in w.project.data["scene"]
        undo_blocks(w)
        assert w.session.state()["objects"] == before and w.project.data == p.data


def v2(folder):
    p = Project.open(ROOT / "examples/V2_J1_J2").save_as(folder / "v2")
    with desk(p, folder) as w:
        w.session.draw_rect("绿区", (0, 240), (100, 80), "green", fill=.2)
        overlays = w.session.engine.viewport_rects.copy()
        w.session.set_target("J1", .12)
        for _ in range(20):
            w.session.step()
        before = w.session.joints()
        assert apply_blocks(w, [GREEN]) == 1 and w.session.joints() == before
        assert w.session.engine.viewport_rects == overlays
        undo_blocks(w)
        assert w.session.joints() == before
        assert w.session.engine.viewport_rects == overlays
        w.findChild(G.QAction, "action_clear_rects").trigger()
        assert not w.session.engine.viewport_rects
        w.session.step()


if __name__ == "__main__":
    app = W.QApplication([])
    with TemporaryDirectory() as temp:
        for check in (exercise, legacy, v2):
            check(Path(temp))
            print(check.__name__, "OK")
