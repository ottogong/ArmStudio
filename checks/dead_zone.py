"""在临时双轴和腕关节工程中验证 F5 死区、全域拖动、路径试算和构型空间。"""
import argparse
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch
from xml.etree import ElementTree as ET

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import numpy as np
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from desktop import await_condition
from studio.collision_planning import FrozenScene, plan
from studio.example_workspace import copy_template
from studio.headless import freeze
from studio.planar_motion import DragScene, PlanarArm
from studio.region_layout import PRESETS
from studio.ui import MainWindow
from studio.workbench_editor_api import ApiReference

SCRIPT = """arm.draw_rect("工作区", (0, 150), (400, 300))
info = arm.set_dead_zone(radius=140, j1=(-40, 80), j2=(30, 180))
assert abs(info["j2"][1] - 160) < 1e-6 and info["clipped"] == ["J2"]
assert info["j3"] is None and arm.get_dead_zone() == info
arm.reset()
"""

WRIST_SCRIPT = """arm.clear_dead_zone()
assert arm.get_dead_zone() is None
info = arm.set_dead_zone(radius=100, j1=(-20, 100), j2=(30, 150), j3=(-60, 70))
assert tuple(info["j3"]) == (-60, 70) and arm.get_dead_zone() == info
"""


def run_editor(w, entry):
    w.scripts.setCurrentIndex(w.scripts.findData(entry))
    w.script_clock.setChecked(True)
    editor = w.show_tool("editor", floating=True)
    editor.project_sources.select(entry)
    def focus():
        editor.activateWindow()
        editor.code.setFocus()
        await_condition(editor.code.hasFocus, "编辑器未获得焦点")

    for name in ("set_dead_zone", "get_dead_zone", "clear_dead_zone"):
        inserted = []

        def insert():
            dialog = W.QApplication.activeModalWidget()
            if isinstance(dialog, ApiReference):
                dialog.search.setText("arm." + name + "(")
                if dialog.list.count() == 1 and dialog.insert.isEnabled():
                    inserted.append(dialog.source.toPlainText())
                    dialog.insert.click()
                else:
                    dialog.reject()

        focus()
        C.QTimer.singleShot(80, insert)
        QTest.keyClick(editor.code, C.Qt.Key.Key_F1)
        assert inserted and inserted[0] in editor.code.toPlainText(), name
    focus()
    QTest.keyClick(editor.sources.stack.currentWidget(), C.Qt.Key.Key_F5)
    await_condition(lambda: not w.runner.active, "F5 脚本未结束")
    assert w.runner.last_result == "脚本完成", w.runner.last_failure
    assert editor.close()


def check_drag(w, capture):
    tip, view, arm = w.tip_drag, w.viewport, w.session
    w.workspace.select("control")
    await_condition(lambda: tip.arm is not None and
                    np.allclose(np.rad2deg(tip.arm.high), (80, 160)), "全域未刷新 J1/J2 上限")
    np.testing.assert_allclose(np.rad2deg(tip.arm.low), (-40, 30))
    np.testing.assert_allclose(tip.curves, PlanarArm(arm.engine).outline())
    tip.fit_action.trigger()
    await_condition(lambda: tip.action.isChecked() and view.tools.frame is not None and
                    not view.dirty and abs(view.elevation + 90) < .2, "全域未定位至俯视图")
    if capture:
        capture.parent.mkdir(parents=True, exist_ok=True)
        assert view.grab().save(str(capture))

    def pixel(q):
        point = tip.arm.point(np.deg2rad(q))
        u, v = view.tools.frame.project(point)
        pos = C.QPoint(round(u * view.width()), round(v * view.height()))
        assert view.rect().contains(pos)
        return pos

    left = C.Qt.MouseButton.LeftButton
    QTest.mousePress(view, left, pos=pixel((30, 95)))
    assert tip.dragging
    QTest.mouseRelease(view, left, pos=pixel((30, 157)))
    assert tip.preview and not tip.preview.valid and "死区" in tip.preview.message, tip.preview
    assert not any(button.isEnabled() for button in (tip.go, tip.test, tip.save))
    QTest.mouseClick(view, left, pos=pixel((45, 110)))
    assert tip.preview.valid and tip.go.isEnabled(), tip.preview
    tip.stage_point(tip.arm.point(np.deg2rad([95, 95])))
    assert not tip.preview.valid
    tip.stage_point(tip.arm.point(np.deg2rad([45, 110])))
    assert tip.preview.valid
    w.findChild(G.QAction, "action_clear_dead_zone").trigger()
    await_condition(lambda: tip.preview is None and np.allclose(
        np.rad2deg(tip.arm.high), (118, 160)), "清除死区后未丢弃旧预览或复原关节范围")
    assert "工作区" in arm.engine.viewport_rects and not arm.trajectory_active


def check_views(w):
    w.workspace.select("layout")
    board = w.workspace.board
    board.load(PRESETS["并排视图"])
    views = w.viewport, board.find("camera").body.widget()
    arm = w.session
    arm.clear_rects()
    for v in views:
        v.azimuth, v.elevation = 90., -90.
        v.center, v.distance = [0., .15, .12], .8
        v.dirty = True
    await_condition(lambda: all(v.tools.frame is not None and not v.dirty for v in views),
                    "未完成双视图构图")
    before = [v.image.copy() for v in views]
    state = arm.engine.state()
    info = arm.set_dead_zone(50, center=(-110, 150))
    np.testing.assert_allclose(info["center"], (-110, 150))
    np.testing.assert_allclose(info["radius"], 50)

    def painted():
        for v, base in zip(views, before):
            for x, inside in [(-110, True), (-75, True), (-42, False)]:
                u, y = v.tools.frame.project(np.array([x/1000, .15, .12]))
                px = int(u * base.width()), int(y * base.height())
                assert base.valid(*px)
                if (v.image.pixelColor(*px) != base.pixelColor(*px)) != inside:
                    return False
        return True

    await_condition(painted, "静止双视图的圆心或半径不正确")
    assert arm.engine.state() == state
    arm.clear_dead_zone()
    await_condition(lambda: all(v.image == base for v, base in zip(views, before)), "清除后底图未恢复")


def check_wrist(w, tmp):
    # 公开示例的腕部改为 ±90°，移开桌面和工件，单独考察会话角度约束。
    project = copy_template(ROOT / "examples/Arm500_R2", tmp / "腕轴")
    project.data["scene"] = []
    path = project.root / project.data["robot"]
    model = ET.parse(path)
    limits = f"{-np.pi / 2} {np.pi / 2}"
    model.find(".//body[@name='wrist']").set("euler", "0 0 0")
    model.find(".//joint[@name='J3']").attrib.update(range=limits, ref="0")
    model.find(".//position[@joint='J3']").set("ctrlrange", limits)
    model.write(path, encoding="utf-8")
    entry = "scripts/腕部角度.py"
    (project.root / entry).write_text(WRIST_SCRIPT, encoding="utf8")
    project.data["scripts"].insert(0, entry)
    project.save()
    assert w.open_project(project.root)
    arm = w.session
    assert arm.get_dead_zone() is None
    run_editor(w, entry)
    info = arm.get_dead_zone()
    np.testing.assert_allclose(info["j3"], (-60, 70))
    np.testing.assert_allclose(np.rad2deg(PlanarArm(arm.engine).high), (100, 150))
    # 二维构型图可以选中 J3，也可以把腕角冻结在图外。
    wrist = freeze(arm, ("J3", "J1"))
    for angle, blocked in ((-61, True), (-60, False), (70, False), (71, True)):
        assert wrist.point(np.deg2rad((angle, 30)))["blocked"] == blocked
    goal = PlanarArm(arm.engine).point(np.deg2rad((30, 100)))
    assert arm.plan_position(goal)["ok"]
    scene = FrozenScene(arm, ["J3"])
    assert plan(scene, {"J3": np.deg2rad(55)}, search=False).ok
    assert plan(scene, {"J3": np.deg2rad(80)}, search=False).code == "goal_collision"
    trial = arm.preview_trajectory([(1.5, {"J3": np.deg2rad(80)})])
    assert not trial["ok"] and trial["first_hit"]["kind"] == "dead_zone"
    arm.reset({"J3": np.deg2rad(80)})
    assert freeze(arm).point(np.deg2rad((30, 95)))["blocked"]
    assert "J3" in arm.plan_position(goal)["reason"]
    arm.reset()
    for bad in ((1,), (2, 2), (4, -4), (-120, -90), (95, 120), (0, np.nan)):
        try:
            arm.set_dead_zone(j3=bad)
        except ValueError:
            assert arm.get_dead_zone() == info
        else:
            raise AssertionError(bad)

    clipped = arm.set_dead_zone(j3=(-120, 80))
    np.testing.assert_allclose(clipped["j3"], (-90, 80))
    assert clipped["clipped"] == ["J3"] and wrist.stale(arm)
    np.testing.assert_allclose(arm.set_dead_zone(j1=(-20, 100))["j3"], (-90, 90))
    arm.clear_dead_zone()
    assert arm.get_dead_zone() is None
    assert not freeze(arm, ("J3", "J1")).point(np.deg2rad((80, 30)))["blocked"]


def exercise(w, entry, tmp, capture):
    arm = w.session
    manifest = (arm.project.root / "project.json").read_bytes()
    assert arm.engine.dead_zone is None
    original = freeze(arm)
    folded = np.deg2rad([30, 157])
    assert not original.point(folded)["blocked"]
    run_editor(w, entry)
    zone = arm.engine.dead_zone
    np.testing.assert_allclose(zone.center, (0., -.15), atol=1e-8)
    assert abs(zone.radius - .14) < 1e-9
    assert "工作区" in arm.engine.viewport_rects and not arm.contacts()
    restricted = freeze(arm)
    assert restricted.point(folded)["blocked"] and not original.point(folded)["blocked"]
    assert restricted.point(np.deg2rad([45, 110]))["blocked"] is False
    assert original.stale(arm) and not restricted.stale(arm)
    check = arm.preview_trajectory([(2, {"J2": folded[1]})])
    assert not check["ok"] and check["first_hit"]["kind"] == "dead_zone"
    assert freeze(arm, ("J2", "J1")).point(folded[::-1])["blocked"]
    for bad in (dict(radius=-1), dict(radius=True), dict(radius=float("inf")), dict(center=(1,)),
                dict(j1=(40, 30)), dict(j2=(163, 180)), dict(j2=(20, float("nan"))),
                dict(j3=(-60, 70))):
        try:
            arm.set_dead_zone(**bad)
        except ValueError:
            assert arm.engine.dead_zone == zone
        else:
            raise AssertionError(bad)
    check_drag(w, capture)
    assert not freeze(arm).point(folded)["blocked"] and restricted.point(folded)["blocked"]
    model = PlanarArm(arm.engine)
    goal = model.point(np.deg2rad([0, 95]))
    trace = DragScene(arm, model).preview(goal)
    assert trace.valid
    # J2 不变时端面沿同心圆周运动，两次采样之间的弦不是真实末端路径。
    arm.set_dead_zone(np.linalg.norm(goal[:2] - model.center[:2]) * 1000)
    assert DragScene(arm, PlanarArm(arm.engine)).preview(goal).valid
    chord = np.mean(trace.path[-2:], axis=0)[:2] * 1000
    arm.set_dead_zone(.001, center=chord.tolist())
    assert DragScene(arm, PlanarArm(arm.engine)).preview(goal).valid
    # 圆比拖动插值步距小，两个端点都在圆外，仍须拒绝途中穿越。
    center = model.point(np.deg2rad([12.25, 95]))[:2] * 1000
    arm.set_dead_zone(.25, center=center.tolist())
    crossed = DragScene(arm, PlanarArm(arm.engine)).preview(goal)
    assert not crossed.valid and "死区" in crossed.message, crossed
    preview = arm.plan_position(goal)
    assert not preview["ok"] and "死区" in preview["reason"] and not preview["points"]
    for names in (["J1"], ["J2", "J1"]):
        scene = FrozenScene(arm, names)
        target = {name: (0. if name == "J1" else np.deg2rad(95)) for name in names}
        path = plan(scene, target, search=False)
        assert path.code == "blocked" and path.hits[0]["contacts"][0]["kind"] == "dead_zone"
    arm.clear_dead_zone()
    check_views(w)
    assert not w._render_failed and arm.clock == 0
    assert (arm.project.root / "project.json").read_bytes() == manifest
    # 默认圆心跟底座，显式坐标留在世界系。两次改位都只操作临时工程。
    for center, pos, expected in ((None, "0 -0.12 0", (0, -.12)),
                                  ((60, 70), "0 -0.14 0", (.06, .07))):
        w.session.set_dead_zone(135, center=center)
        w.select_node("base", "base")
        w.fields.widgets["pos"].setText(pos)
        w.apply_properties()
        np.testing.assert_allclose(w.session.engine.dead_zone.center, expected, atol=1e-8)
    other = copy_template(ROOT / "examples/bench", tmp / "新工程")
    assert w.open_project(other.root) and w.session.engine.dead_zone is None
    check_wrist(w, tmp)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capture", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory() as directory:
        tmp = Path(directory)
        os.environ["ARMSTUDIO_SETTINGS_DIR"] = str(tmp / "settings")
        app = W.QApplication([])
        if app.platformName() == "offscreen":
            for font in ("msyh.ttc", "msyhbd.ttc", "segoeui.ttf"):
                G.QFontDatabase.addApplicationFont("C:/Windows/Fonts/" + font)
            app.setFont(G.QFont("Microsoft YaHei UI"))
        project = copy_template(ROOT / "examples/V2_J1_J2", tmp / "双轴")
        entry = "scripts/死区.py"
        (project.root / entry).write_text(SCRIPT, encoding="utf8")
        project.data["scripts"].insert(0, entry)
        project.save()
        window = MainWindow(project)
        window.setAttribute(C.Qt.WidgetAttribute.WA_DontShowOnScreen)
        window.resize(1350, 840)
        window.workspace.select("control")
        window.show()
        try:
            exercise(window, entry, tmp, args.capture)
            print("F1 插入与 F5、腕角读回与交集、全域刷新、拖动、圆边及穿圈、构型快照、双视图、底座改位和工程隔离通过")
        finally:
            with patch.object(W.QMessageBox, "question", return_value=W.QMessageBox.Discard):
                window.close()
            QTest.qWait(50)
