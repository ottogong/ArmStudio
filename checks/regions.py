"""V3 区域管理的 Qt 回归。使用临时工程与设置，按需传入截图目录。"""
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

# 编程工作区会聚焦编辑器。默认隔离桌面输入，原生验证在独立桌面指定 windows。
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6 import QtCore as C, QtWidgets as W
from PySide6.QtTest import QTest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from studio.block_sync import apply_blocks, undo_blocks
from studio.recent_projects import RecentProjects
from studio.region_layout import DEFAULT, PRESETS, LayoutStore
from studio.region_panels import Panel
from studio.start_plane import desktop_project
from studio.ui import MainWindow


def window(project, folder):
    w = MainWindow(project, recent=RecentProjects(folder / "startup.json"))
    w.setAttribute(C.Qt.WidgetAttribute.WA_DontShowOnScreen)
    w.resize(1300, 810)
    w.workspace.select("layout")
    w.show()
    QTest.qWait(250)
    return w


def capture(w, path, name):
    QTest.qWait(180)
    assert not w._render_failed
    assert not any(a.failed for a in w.workspace.board.leaves())
    if path:
        path.mkdir(parents=True, exist_ok=True)
        assert w.grab().save(str(path / (name + ".png")))


def exercise(folder, images):
    project = desktop_project(folder)
    data = (project.root / "project.json").read_bytes()
    w = window(project, folder)
    session, ws = w.session, w.workspace
    board = ws.board
    initial_view = w.viewport.tools.snapshot()
    assert board.root.dump() == DEFAULT
    capture(w, images, "workplane")
    assert w.plane_tools.isVisible() and not w.joint_panel.isVisible()
    assert not w.viewport.image.isNull() and w.tree.isVisible()
    view = board.find("view")
    left = C.Qt.MouseButton.LeftButton
    QTest.mouseClick(view.header.buttons["H"], left)
    QTest.qWait(190)
    second = board.find("camera")
    v = second.body.widget()
    assert not v.image.isNull() and v.azimuth != w.viewport.azimuth
    before = v.azimuth
    QTest.mousePress(v, left, pos=C.QPoint(70, 80))
    QTest.mouseMove(v, C.QPoint(125, 90))
    QTest.mouseRelease(v, left, pos=C.QPoint(125, 90))
    assert v.azimuth != before and w.viewport.tools.snapshot() == initial_view
    right = board.find("right")
    right.header.populate()
    next(a for a in right.header.menu.actions() if a.data() == "objects").trigger()
    QTest.mouseClick(right.header.buttons["V"], left)
    QTest.qWait(80)
    assert board.find("joints") and not board.find("right")
    # 键盘或拖动改变比例后，放大和缩小均不丢失分隔线。
    board.root.moveSplitter(195, 1)
    before = board.root.sizes()
    tree = board.root.dump()
    assert abs(tree[1] - before[0]/sum(before)) < .001
    QTest.mouseDClick(view.header, left, pos=C.QPoint(160, 10))
    QTest.qWait(65)
    assert board.enlarged is view and w.viewport.isVisible() and not v.isVisible()
    assert not view.header.actions["H"].isEnabled()
    assert board.root.dump() == tree
    ws.zoom_area.trigger()
    QTest.qWait(65)
    assert board.enlarged is None and v.isVisible() and abs(board.root.sizes()[0] - before[0]) <= 2
    w.resize(600, 460)
    QTest.qWait(120)
    assert board.enlarged is view and board.auto_focus
    board.focus_area(second)
    assert v.isVisible() and not w.viewport.isVisible()
    w.resize(1300, 810)
    QTest.qWait(120)
    assert board.enlarged is None and board.root.dump() == tree
    # 主视图、工程树等独占面板互换时既不丢编辑，也不复制现场。
    board.change(second, "view")
    assert second.body.widget() is ws.view and view.body.widget() is v
    board.change(view, "view")
    for mode in ("control", "observe", "layout", "program", "layout"):
        ws.select(mode)
        QTest.qWait(90)
        assert w.session is session and w.viewport.tools.snapshot() == initial_view
    assert board.root.dump() == tree and v.azimuth != before
    with patch.object(W.QInputDialog, "getText", return_value=("调试", True)):
        ws.save_layout.trigger()
    assert board.store.active == "调试"
    # 共享的菜单动作和切换方案不能反复触发原来的按钮。
    ws.layouts.menu().aboutToShow.emit()
    next(a for a in ws.layouts.menu().actions() if a.text() == "并排视图").trigger()
    assert board.root.dump() == PRESETS["并排视图"]
    board.find("view").header.actions["close"].trigger()
    assert board.root.dump() == "camera"
    assert not board.root.header.actions["close"].isEnabled()
    board.change(board.root, "view")
    board.split(board.root, "V")
    board.merge(board.find("camera"))
    assert board.root.dump() == "view" and w.viewport.isVisible()
    board.load(tree)
    # 普通注册面板只接收当前的 state，无需持有 Session。
    board.panels["test"] = Panel("测试面板", lambda host: W.QLabel("使用当前仿真"))
    board.change(board.find("objects"), "test")
    assert board.find("test").body.widget().text() == "使用当前仿真"
    board.load(tree)
    for bad in (None, "unknown", ["H", -1, "view", "tree"], ["W", .5, "view", "tree"],
                ["H", .5, "view", "view"], ["V", float("nan"), "tree", "view"]):
        try:
            board.load(bad)
        except ValueError:
            assert board.root.dump() == tree and w.session is session
        else:
            raise AssertionError(bad)
    assert (project.root / "project.json").read_bytes() == data
    assert not w.workbenches["editor"].code.document().isModified()
    assert w.close()
    QTest.qWait(70)
    w = window(project, folder)
    board = w.workspace.board
    assert board.root.dump() == tree and board.find("camera").isVisible()
    assert abs(board.root.sizes()[0] - before[0]) < 3
    # 现有冻结管道替换仿真会话后，两个视口与坐标表都应显示新的现场。
    aux = board.find("camera").body.widget()
    cameras = [w.viewport.tools.snapshot(), aux.tools.snapshot()]
    rows = [dict(id=i+1, color=c, x_mm=x, y_mm=y, theta_deg=20*i)
            for i, (c,x,y) in enumerate([("R", -120, 80), ("B", 60, 25), ("G", 100, 150)])]
    assert apply_blocks(w, rows) == 3
    QTest.qWait(240)
    assert board.find("objects").body.widget().rowCount() == 4
    assert [w.viewport.tools.snapshot(), aux.tools.snapshot()] == cameras
    assert board.root.dump() == tree and not aux.image.isNull()
    undo_blocks(w)
    QTest.qWait(180)
    assert board.find("objects").body.widget().rowCount() == 1
    assert (project.root / "project.json").read_bytes() == data
    w.close()
    print("split, resize, swap, maximize, compact, merge, save, reopen, block sync and undo OK")

    bench = desktop_project(folder, ROOT / "examples/bench/project.json")
    w = window(bench, folder)
    board = w.workspace.board
    board.load(PRESETS["双视图与数据"])
    capture(w, images, "two-views")
    board.load(["H", .7, ["V", .63, "view", "log"], ["V", .56, "camera", "joints"]])
    w.session.step()
    capture(w, images, "workspace")
    assert board.find("joints").body.widget().rowCount() == len(w.session.joints())
    for _ in range(2):
        for preset in PRESETS.values():
            board.load(preset)
            QTest.qWait(90)
            assert board.root.dump() == preset
            assert not any(a.failed for a in board.leaves())
    w.close()
    store = LayoutStore(folder)
    raw = store.path.read_bytes()
    with patch("studio.region_layout.atomic_write", side_effect=PermissionError):
        try:
            store.save("未写入", DEFAULT, board.panels)
        except PermissionError:
            assert store.path.read_bytes() == raw and store.active == "调试"
        else:
            raise AssertionError("unexpected write")
    store.remove("调试")
    assert not LayoutStore(folder).saved
    for bad in ("broken", json.dumps({"version": 1, "layouts": {"x":"unknown"}, "active":"x"})):
        store.path.write_text(bad, encoding="utf-8")
        broken = LayoutStore(folder)
        assert broken.initial(board.panels) == DEFAULT and broken.warning
        assert store.path.read_text(encoding="utf-8") == bad
    print("presets, table, independent views, storage recovery OK")


if __name__ == "__main__":
    app = W.QApplication([])
    app.setQuitOnLastWindowClosed(False)
    with TemporaryDirectory() as directory:
        os.environ["ARMSTUDIO_SETTINGS_DIR"] = directory
        exercise(Path(directory), Path(sys.argv[1]) if len(sys.argv)>1 else None)
