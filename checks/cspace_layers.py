"""临时 V2 工程，验证脚本构型图层、矩形交集、F5 传递与三维预览。"""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import numpy as np
from PySide6 import QtCore as C, QtWidgets as W
from PySide6.QtTest import QTest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from desktop import await_condition
from studio.example_workspace import copy_template
from studio.headless import freeze, open_project
from studio.ui import MainWindow


def headless(arm):
    # 非方阵、非等步长，故意让 i 和 j 互换时结果明显不同。
    grid = [[SimpleNamespace(i=i, j=j, x=10*i, y=10*j, ids=[]) for j in range(4)] for i in range(3)]
    grid[1][2].ids = ["R1", "G2"]
    params = dict(origin=(-10, 70), step=(10, 5))
    before = arm.engine.state()
    arm.draw_rect("部分", (0, 10), (40, 10), "blue", angle=90, fill=.25)
    arm.draw_rect("斜线", (10, 10), (30, 6), "green", angle=45)
    arm.draw_rect("远处", (900, 900), (10, 10))
    arm.draw_rect("试夹/左", (10, 10), (27, 11), dashed=True, zone=False)
    zones = arm.draw_cspace("投影", grid, **params, blocks={"R1": SimpleNamespace(angle=17)})
    assert set(zones) == {"部分", "斜线", "远处"}
    assert zones["部分"] == grid[0] and zones["远处"] == []
    assert zones["斜线"] == [grid[i][i] for i in range(3)]
    assert zones["斜线"][0] is zones["部分"][0] is grid[0][0]
    layer = arm.cspace_layers["投影"]
    assert layer.ids[1, 2] == ("R1", "G2") and layer.angles["R1"] == 17
    assert layer.xy.shape == (3, 4, 2) and layer.zones["部分"].mask.sum() == 4
    assert layer.zones["部分"].fill == .25 and layer.zones["远处"].fill == 0
    np.testing.assert_allclose(layer.point(1, 2), np.deg2rad((0, 80)))
    assert layer.nearest(np.deg2rad((.1, 80.1))) == (1, 2)
    assert layer.nearest(np.deg2rad((90, 140))) is None
    grid[1][2].ids.clear()
    assert layer.ids[1, 2] == ("R1", "G2")

    # 输入错误应完整保留先前图层。
    for cells, origin, step in ((grid, (0, 0), 0), (grid, (0, np.nan), 1), (grid, (0, 0), (1, -1)),
                                (grid[:1] + [grid[1][:1]], (0, 0), 1)):
        with np.testing.assert_raises(ValueError):
            arm.draw_cspace("投影", cells, origin=origin, step=step)
        assert arm.cspace_layers["投影"] is layer
    for bad in (-.1, 1.01, np.nan):
        with np.testing.assert_raises(ValueError):
            arm.draw_cspace("投影", grid, **params, zone_fill=bad)
        assert arm.cspace_layers["投影"] is layer

    # 先有图层，再增删或改动矩形。原先拿到的脚本名单仍保留当时的格点。
    assert set(layer.zones) == set(zones)
    for enabled in (True, False, True):
        arm.draw_rect("试夹/左", (10, 10), (27, 11), dashed=True, zone=enabled)
        current = arm.cspace_layers["投影"].zones
        assert ("试夹/左" in current) == enabled
        if enabled:
            assert current["试夹/左"].mask[1, 1]
    arm.draw_rect("试夹/右", (20, 10), (27, 11), zone=False)
    arm.clear_rects(prefix="试夹/")
    assert set(arm.cspace_layers["投影"].zones) == set(arm.engine.viewport_rects) == set(zones)
    arm.draw_rect("远处", (20, 30), (2, 2))
    assert arm.cspace_layers["投影"].zones["远处"].mask[2, 3] and zones["远处"] == []
    arm.clear_rects("远处")
    assert "远处" not in arm.cspace_layers["投影"].zones
    arm.draw_rect("远处", (900, 900), (10, 10))
    assert not arm.cspace_layers["投影"].zones["远处"].mask.any()

    # 自定义角度范围与圆形死区同时裁剪，恰在圆周仍可计入。
    arm.set_dead_zone(10, center=(10, 10), j1=(-10, 10), j2=(75, 85))
    clipped = arm.cspace_layers["投影"]
    assert not clipped.valid[1, 1] and clipped.valid[0, 1]
    assert clipped.zones["斜线"].mask.sum() == 1 and len(zones["斜线"]) == 3
    zones = arm.draw_cspace("投影", grid, **params)
    assert zones["部分"] == grid[0][1:] and zones["斜线"] == [grid[2][2]]
    arm.clear_dead_zone()
    assert arm.cspace_layers["投影"].zones["斜线"].mask.sum() == 3 and len(zones["斜线"]) == 1
    for alpha in (0, .75, 1):
        arm.draw_cspace("投影", grid, **params, zone_fill=alpha)
        assert all(z.fill == alpha for z in arm.cspace_layers["投影"].zones.values())
        assert arm.engine.viewport_rects["部分"].fill == .25
    zones = arm.draw_cspace("投影", grid, origin=(110, 150), step=10)
    assert zones["部分"] == grid[0][:2]  # V2 上限 J1=118°、J2=160°
    assert zones["斜线"] == [grid[0][0]]
    assert arm.draw_cspace("投影", grid, **params, zones=False) == {}
    assert len(arm.cspace_layers) == 1 and not arm.cspace_layers["投影"].zones

    arm.draw_cspace_points("点", [grid[2][3]], color="blue")
    arm.draw_cspace_path("线", [(0, 80), (10, 85)])
    with np.testing.assert_raises(ValueError):
        arm.draw_cspace_path("线", [(0, 80), (10, 175)])
    np.testing.assert_allclose(arm.cspace_layers["点"].points, np.deg2rad([[10, 85]]))
    np.testing.assert_allclose(arm.cspace_layers["线"].points, np.deg2rad([[0, 80], [10, 85]]))
    arm.clear_cspace("点")
    assert set(arm.cspace_layers) == {"投影", "线"}
    arm.clear_cspace()
    assert not arm.cspace_layers and len(arm.engine.viewport_rects) == 3
    with np.testing.assert_raises(ValueError):
        arm.draw_cspace_points("点", [grid[1][1]])
    arm.draw_cspace_points("点", [grid[1][1]], **params)
    np.testing.assert_allclose(arm.cspace_layers["点"].points, np.deg2rad([[0, 75]]))
    arm.clear_cspace()
    assert arm.engine.state() == before


# 故意将类定义在脚本内。只有数值、编号等快照可以传给界面进程。
SCRIPT = """from math import radians, cos, sin

class Cell:
    def __init__(self, i, j):
        self.i, self.j, self.ids = i, j, []
        a, b = radians(-20 + 3*i), radians(30 + 4*j)
        self.x = 300*cos(a) + 250*cos(a+b)
        self.y = -150 + 300*sin(a) + 250*sin(a+b)

class Grid(list):
    pass

class Block:
    angle = 31

grid = Grid([[Cell(i, j) for j in range(31)] for i in range(41)])
target = grid[10][15]
target.ids = ["B7"]
grid[29][22].ids = ["R8"]
grid.marked = [target, grid[29][22]]
arm.draw_rect("范围", (0, 0), (1500, 1500), fill=.1)
arm.draw_rect("目标", (target.x, target.y), (4, 4), "blue")
arm.draw_rect("试夹/左", (target.x, target.y), (27, 11), dashed=True, zone=False)
zones = arm.draw_cspace("方块", grid, origin=(-20, 30), step=(3, 4), blocks={"B7": Block()}, zone_fill=.4)
assert zones["目标"] == [target] and "试夹/左" not in zones
arm.draw_cspace_points("候选", zones["目标"])
arm.draw_cspace_path("路线", [grid[0][0], target])
arm.clear_cspace("候选")
"""


def flipped_layers(dock, scene):
    canvas = dock.view.canvas
    actions = {a.objectName(): a for a in dock.layers.menu().actions()}
    flip_x, flip_y = actions["configurationFlipX"], actions["configurationFlipY"]
    box_x, box_y = (dock.view.findChild(W.QCheckBox, "configurationFlipBox" + axis) for axis in "XY")
    assert all(a.isCheckable() and not a.isChecked() for a in (flip_x, flip_y, box_x, box_y))
    # R8 的两轴角均高于模型范围中点。用实际画布检查四个象限，避免正反变换同时出错。
    q = np.deg2rad((67, 118))
    for toggle, left, bottom in ((flip_x.trigger, True, False), (flip_y.trigger, True, True),
                                 (box_x.click, False, True), (box_y.click, False, False)):
        frame = dock.frame
        toggle()
        assert (flip_x.isChecked(), flip_y.isChecked()) == (left, bottom)
        assert (box_x.isChecked(), box_y.isChecked()) == (left, bottom)
        assert dock.overlay() and dock.frame is frame
        dock.clear_line()
        W.QApplication.processEvents()
        image = canvas.grab().toImage()
        pos = canvas.pixel(q)
        center = canvas.plot_rect().center()
        assert (pos.x() < center.x(), pos.y() > center.y()) == (left, bottom)
        color = image.pixelColor((pos * image.devicePixelRatio()).toPoint())
        assert color.red() > color.blue() + 60, (left, bottom, color.name())
        QTest.mouseClick(canvas, C.Qt.MouseButton.LeftButton, pos=pos.toPoint())
        await_condition(dock.overlay, "翻转后选点未联动三维预览")
        assert "R8" in dock.script_info.text() and "grid[29][22]" in dock.script_info.text()
        np.testing.assert_allclose(dock.frame["q"], q)
        np.testing.assert_allclose(dock.frame["xyz"], scene.point(q)["xyz"])


def desktop(w, entry):
    arm = w.session
    before = arm.engine.state()
    scene = freeze(arm)
    w.scripts.setCurrentIndex(w.scripts.findData(entry))
    w.script_clock.setChecked(True)
    editor = w.show_tool("editor", floating=True)
    editor.project_sources.select(entry)
    editor.activateWindow()
    editor.code.setFocus()
    await_condition(editor.code.hasFocus, "编辑器未获得焦点")
    QTest.keyClick(editor.sources.stack.currentWidget(), C.Qt.Key.Key_F5)
    await_condition(lambda: not w.runner.active, "等待 F5 超时")
    assert w.runner.last_result == "脚本完成", w.runner.last_failure
    assert editor.close()
    assert set(arm.cspace_layers) == {"方块", "路线"}
    assert "试夹/左" in arm.engine.viewport_rects and "试夹/左" not in arm.cspace_layers["方块"].zones
    assert arm.engine.viewport_rects["范围"].fill == .1
    np.testing.assert_allclose(arm.cspace_layers["路线"].points, np.deg2rad([[-20, 30], [10, 90]]))

    dock = w.show_tool("cspace")
    view = dock.view
    q = np.deg2rad((10, 90))
    await_condition(lambda: dock.exposed and "B7" in view.custom_text(q), "脚本层未显示")
    for field in ("目标", "grid[10][15]", "31.00°"):
        assert field in view.custom_text(q), view.custom_text(q)
    dock.script_menu()
    area = next(a for a in dock.script_actions if "目标" in a.text())
    projection = next(a for a in dock.script_actions if "方块" in a.text())
    area.trigger()
    assert "目标" not in view.custom_text(q) and "B7" in view.custom_text(q)
    area.trigger()
    projection.trigger()
    assert not view.custom_text(q)
    projection.trigger()
    assert "目标" in view.custom_text(q)
    # 在空白格点核对实际图层像素。临时覆盖透明度不修改三维矩形或脚本快照。
    assert dock.fill_menu.menuAction().isVisible()
    for label, value in (("50%", .5), ("仅轮廓", 0), ("跟随脚本", .4)):
        next(a for a in dock.fill_group.actions() if a.text() == label).trigger()
        layer = next(v for v in view.custom_layers if v.kind == "grid")
        assert layer.zones["范围"].fill == value
        view.canvas.grab()
        offset = view.canvas.pixel(layer.point(20, 10)) - view.canvas.plot_rect().topLeft()
        opacity = view.canvas.custom_image.pixelColor(offset.toPoint()).alpha()
        assert abs(opacity - 255 * value) <= 1, (opacity, value)
        assert arm.cspace_layers["方块"].zones["范围"].fill == .4
        assert arm.engine.viewport_rects["范围"].fill == .1
    dock.map_btn.click()
    await_condition(lambda: dock.future is None, "等待物理碰撞图超时")
    assert dock.grid["checked"] == 61**2 and "B7" in view.custom_text(q)
    hit = view.canvas.pixel(np.deg2rad((10.4, 90.6))).toPoint()
    # 按住期间状态栏会换行，移动绘图区边界。鼠标不动时松开仍应命中同一个格点。
    screen = view.canvas.mapToGlobal(hit)
    QTest.mousePress(view.canvas, C.Qt.MouseButton.LeftButton, pos=hit)
    await_condition(dock.overlay, "点选格点未联动三维预览")
    QTest.qWait(120)
    QTest.mouseRelease(view.canvas, C.Qt.MouseButton.LeftButton, pos=view.canvas.mapFromGlobal(screen))
    QTest.qWait(80)
    np.testing.assert_allclose(dock.frame["q"], q)
    np.testing.assert_allclose(dock.frame["xyz"], scene.point(q)["xyz"])
    assert not dock.frame["blocked"] and arm.engine.state() == before
    flipped_layers(dock, scene)
    assert arm.engine.state() == before and dock.grid["checked"] == 61**2
    dock.script_menu()
    next(a for a in dock.script_actions if "预览路径" in a.text()).trigger()
    assert dock.script_route is arm.cspace_layers["路线"] and dock.overlay()
    np.testing.assert_allclose(dock.line[0]["q"], np.deg2rad((-20, 30)))
    np.testing.assert_allclose(dock.line[-1]["q"], q)
    dock.slider.setValue(0)
    np.testing.assert_allclose(dock.frame["xyz"], scene.point(np.deg2rad((-20, 30)))["xyz"])
    arm.clear_cspace("路线")
    await_condition(lambda: not dock.overlay(), "移除脚本路线后仍在预览旧路径")
    assert "B7" in view.custom_text(q)
    arm.clear_cspace()
    await_condition(lambda: "B7" not in view.custom_text(q), "已清除的图层仍然可见")
    assert not dock.fill_menu.menuAction().isVisible()
    assert dock.grid["checked"] == 61**2 and arm.engine.state() == before


if __name__ == "__main__":
    with TemporaryDirectory() as folder:
        tmp = Path(folder)
        os.environ["ARMSTUDIO_SETTINGS_DIR"] = str(tmp / "settings")
        project = copy_template(ROOT / "examples/V2_J1_J2", tmp / "双轴")
        with open_project(project.root) as arm:
            headless(arm)
        entry = "scripts/图层.py"
        (project.root / entry).write_text(SCRIPT, encoding="utf8")
        project.data["scripts"].insert(0, entry)
        project.save()
        manifest = (project.root / "project.json").read_bytes()
        app = W.QApplication([])
        window = MainWindow(project)
        window.setAttribute(C.Qt.WidgetAttribute.WA_DontShowOnScreen)
        window.resize(1350, 840)
        window.workspace.select("control")
        window.show()
        try:
            desktop(window, entry)
            assert not window._render_failed
        finally:
            with patch.object(W.QMessageBox, "question", return_value=W.QMessageBox.Discard):
                window.close()
            QTest.qWait(50)
        assert manifest == (project.root / "project.json").read_bytes()
        print("构型图层、旋转区域交集、透明度、双轴翻转、无效输入、F5、碰撞图共存和三维预览通过")
