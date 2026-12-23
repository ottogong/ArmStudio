"""临时工程内运行 F5，核对静止双视口的世界坐标矩形与相机、物理隔离。"""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import numpy as np
from PySide6 import QtCore as C, QtWidgets as W
from PySide6.QtTest import QTest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from desktop import await_condition
from studio.example_workspace import copy_template
from studio.region_layout import PRESETS
from studio.ui import MainWindow


SCRIPT = """arm.draw_rect("暂存", (60, -65), (80, 40), "yellow", fill=1)
arm.clear_rects("暂存")
arm.draw_rect("起点", (-80, -60), (100, 32), "magenta", angle=30, z=4, width=3, fill=.9)
arm.draw_rect("试夹/旧", (60, -65), (80, 40), "yellow", fill=1)
arm.clear_rects(prefix="试夹/")
arm.draw_rect("试夹/左", (60, -65), (27, 11), "cyan", angle=30, width=1.2, fill=.5, dashed=True, zone=False)
"""


def check_finger(engine):
    # 在俯视图沿旋转后的长边取样，检查实段、间隔及半透明中心，不规定虚线段数。
    image = engine.render(480, 320, 90, -89.9, .08, [.060, -.065, 0])
    frame = engine.pick_frame(None, False)
    c, s = np.cos(np.pi/6), np.sin(np.pi/6)

    def cyan(x, y):
        point = np.array([60 + c*x - s*y, -65 + s*x + c*y, 0]) / 1000
        u, v = frame.project(point)
        r, g, b = image[int(v*320), int(u*480)].astype(int)
        return min(g, b) - r

    edge = np.array([cyan(x, 4.9) for x in np.linspace(-12, 12, 81)])
    assert np.any(np.diff(np.flatnonzero(edge > 100)) > 1), edge
    assert edge.min() < 40 < cyan(0, 0) < edge.max() - 30, edge


def exercise(w, tmp):
    arm = w.session
    board = w.workspace.board
    board.load(PRESETS["并排视图"])
    views = (w.viewport, board.find("camera").body.widget())

    def frame_table():
        await_condition(lambda: all(v.tools.frame is not None and
                                    v.tools.frame.model is w.session.engine.model for v in views),
                        "双视口未载入当前场景")
        for view, elevation in zip(views, (-50, -89.9)):
            view.azimuth, view.elevation = 90., elevation
            view.center, view.distance = [.04, .03, 0], .72
            view.dirty = True
        await_condition(lambda: all(not v.dirty for v in views), "未完成初次构图")

    frame_table()
    initial = [v.image.copy() for v in views]
    cameras = [v.tools.snapshot() for v in views]
    physics, sensors = arm.engine.state(), arm.sensors()
    rgbd = arm.capture(depth=True)

    def painted(*expected):
        # 第一中心、沿 +30° 长轴的内部点、镜像外部点、第二中心。按视口各自的相机投影。
        points = [(-80, -60, 4), (-50, -43, 4), (-50, -77, 4), (60, -65, 0)]
        for v, base in zip(views, initial):
            for p, visible in zip(points, expected):
                u, y = v.tools.frame.project(np.array(p) / 1000)
                xy = int(u * base.width()), int(y * base.height())
                assert base.valid(*xy)
                a, b = base.pixelColor(*xy).getRgb(), v.image.pixelColor(*xy).getRgb()
                if (max(abs(x - z) for x, z in zip(a, b)) > 45) != visible:
                    return False
        return True

    entry = arm.project.root / "scripts/rects.py"
    entry.write_text(SCRIPT, encoding="utf8")
    w.runner.start(entry, command_clock=True)
    await_condition(lambda: not w.runner.active, "F5 脚本未结束")
    assert w.runner.last_result == "脚本完成", w.runner.last_failure
    await_condition(lambda: painted(True, True, False, True), "F5 绘制或逆时针旋转失败")
    assert set(arm.engine.viewport_rects) == {"起点", "试夹/左"}
    check_finger(arm.engine)
    assert arm.clock == 0 and arm.status == "paused"
    assert (arm.engine.state(), arm.sensors()) == (physics, sensors)
    assert [v.tools.snapshot() for v in views] == cameras
    after = arm.capture(depth=True)
    for key in ("bgr", "depth"):
        assert np.array_equal(rgbd[key], after[key], equal_nan=True), key

    for bad in ({"prefix": ""}, {"prefix": " "}, {"prefix": 1}, {"name": "起点", "prefix": "试夹/"}):
        with np.testing.assert_raises(ValueError):
            arm.clear_rects(**bad)
    assert set(arm.engine.viewport_rects) == {"起点", "试夹/左"}
    arm.clear_rects(prefix="试夹/")
    await_condition(lambda: painted(True, True, False, False), "按前缀清除失败")
    arm.draw_rect("起点", (60, -65), (80, 40), (0, 1, 1), fill=1)
    await_condition(lambda: painted(False, False, False, True), "同名改位未刷新")
    for bad in ({"fill": 2}, {"angle": float("nan")}, {"color": (0, 0, 2)}, {"width": -1},
                {"dashed": 1}, {"zone": "False"}):
        try:
            arm.draw_rect("起点", (0, 0), (10, 10), **bad)
        except ValueError:
            pass
        else:
            raise AssertionError(bad)
    arm.reset()
    arm.draw_rect("第二个", (-80, -60), (36, 30), "red", fill=1)
    await_condition(lambda: painted(True, False, False, True), "复位或非法输入丢失有效矩形")
    arm.clear_rects("起点")
    await_condition(lambda: painted(True, False, False, False), "按名称清除失败")
    arm.clear_rects()
    await_condition(lambda: all(v.image == base for v, base in zip(views, initial)), "清空未恢复底图")
    assert arm.clock == 0 and not w._render_failed

    arm.draw_rect("旧场景", (60, -65), (80, 40), "yellow", fill=1)
    await_condition(lambda: painted(False, False, False, True), "换工程前未绘制")
    other = copy_template(ROOT / "examples/bench", tmp / "另一个工程")
    assert w.open_project(other.root)
    frame_table()
    assert painted(False, False, False, False)


if __name__ == "__main__":
    app = W.QApplication([])
    with TemporaryDirectory() as directory:
        os.environ["ARMSTUDIO_SETTINGS_DIR"] = directory
        tmp = Path(directory)
        window = MainWindow(copy_template(ROOT / "examples/bench", tmp / "双视口"))
        window.setAttribute(C.Qt.WidgetAttribute.WA_DontShowOnScreen)
        window.resize(1300, 810)
        window.workspace.select("layout")
        window.show()
        try:
            exercise(window, tmp)
            print("F5、静止双视口、矩形更新与清除、场景切换和 RGB-D 隔离通过")
        finally:
            window.close()
            QTest.qWait(50)
