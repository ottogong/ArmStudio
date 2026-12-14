"""用临时工程回归区域、工具实例、编辑状态和拖回后的资源释放。"""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from studio.recent_projects import RecentProjects
from studio.region_layout import DEFAULT, PRESETS
from studio.start_plane import desktop_project
from studio.tool_areas import TITLES
from studio.ui import MainWindow


def show(project, profile):
    w = MainWindow(project, recent=RecentProjects(profile / "startup.json"))
    w.resize(1350, 820)
    w.workspace.select("layout")
    w.show()
    QTest.qWait(160)
    return w


def check(profile, images):
    profile = Path(profile)
    os.environ["ARMSTUDIO_SETTINGS_DIR"] = str(profile)
    bench = desktop_project(profile, ROOT / "examples/bench/project.json")
    plane = desktop_project(profile)
    w = show(bench, profile)
    ws = w.workspace
    board = ws.board
    session, camera = w.session, w.viewport.tools.snapshot()

    def trigger(name):
        action = w.findChild(G.QAction, "action_" + name)
        assert action and action.isEnabled()
        action.trigger()
        QTest.qWait(60)

    def drag(key, target, side):
        x, y = target.width()//2, target.height()//2
        point = {"top": (x, 5), "bottom": (x, 2*y-6), "right": (2*x-6, y),
                 "left": (5,y), "center": (x,y)}[side]
        position = target.mapToGlobal(C.QPoint(*point))
        assert board.drag.begin(key, position)
        assert board.drag.preview.side == side
        assert board.drag.finish(position)
        QTest.qWait(85)
        assert board.find(key) and board.find(key).isVisible()
        assert not board.drag.preview.isVisible()

    def capture(name):
        if images:
            images.mkdir(exist_ok=True, parents=True)
            assert w.grab().save(str(images / (name + ".png")))

    directions = ["left", "right", "top", "bottom", "center"]
    for i, key in enumerate(TITLES):
        trigger(key)
        window = w.workbenches[key]
        assert window.isVisible() and not window.isWindow(), key
        assert board.find(key) and len(board.leaves()) == 3
        trigger("float_" + key)
        assert window.isWindow() and window.isVisible() and board.root.dump() == DEFAULT
        side = directions[i % 5]
        drag(key, board.find("view"), side)
        assert w.workbenches[key] is window and window.isVisible() and not window.isWindow(), key
        assert len(board.leaves()) == (3 if side == "center" else 4)
        if key == "gamepad":
            assert w.gamepad_dock.in_region(window) and window.jog.phase == "off"
        board.find(key).header.actions["close"].trigger()
        QTest.qWait(70)
        assert key not in w.workbenches and board.root.dump() == DEFAULT, key
        assert w.session is session and w.viewport.tools.snapshot() == camera
    print("tool menu, floating, reparent, five targets, close OK", len(TITLES))

    # 在编辑器真实持有键盘焦点时，移出并反复改变相邻区域，防止旧焦点链复发。
    trigger("editor")
    editor = w.workbenches["editor"]
    editor.code.setFocus()
    editor.code.appendPlainText("# V3 unsaved content")
    draft = editor.code.toPlainText()
    editor.set_breakpoints([1])
    area = board.find("editor")
    with patch.object(editor, "may_leave", return_value=False):
        area.header.actions["close"].trigger()
    assert editor.isVisible() and w.workbenches["editor"] is editor
    header = area.header
    start = header.rect().center()
    left = C.Qt.MouseButton.LeftButton
    QTest.mousePress(header, left, pos=start)
    QTest.mouseMove(header, start+C.QPoint(70, 60))
    QTest.mouseRelease(header, left, pos=start+C.QPoint(70, 60))
    QTest.qWait(85)
    assert editor.isWindow() and editor.isVisible()
    drag("editor", board.find("view"), "bottom")
    for key in ("instruments", "planning", "instruments", "runs"):
        trigger("float_" + key)
        drag(key, board.find("view"), "left")
        board.find(key).header.actions["close"].trigger()
        QTest.qWait(60)
    for mode in ("program", "layout", "observe", "layout"):
        ws.select(mode)
        QTest.qWait(75)
    assert editor.code.toPlainText() == draft and editor.code.document().isModified()
    assert editor.breakpoints() == [1] and editor.isVisible() and w.session is session
    editor.code.document().setModified(False)
    assert not w._render_failed
    board.load(PRESETS["场景与路径试算"])
    QTest.qWait(180)
    assert w.workbenches["planning"].isVisible() and w.viewport.isVisible()
    w.statusBar().clearMessage()
    capture("tool-planning")
    # 恢复与切换工程时工具必须重新绑定项目，不得保留已销毁的旧会话。
    board.store.save("路径", board.root.dump(), board.panels)
    assert w.open_project(plane.root)
    QTest.qWait(120)
    assert w.workbenches["planning"].bound is w.session
    assert not w.workbenches["planning"].isWindow()
    w.block_receiver.close()
    assert w.close()
    w.deleteLater()
    QTest.qWait(70)
    w = show(bench, profile)
    assert w.workbenches["planning"].isVisible() and not w.workbenches["planning"].isWindow()
    assert w.workspace.board.root.dump() == PRESETS["场景与路径试算"]
    assert w.close()
    w.deleteLater()
    QTest.qWait(60)
    print("editor draft, cancel, header drag, mode switching, project switching and restart OK")


if __name__ == "__main__":
    app = W.QApplication([])
    app.setQuitOnLastWindowClosed(False)
    with TemporaryDirectory() as tmp, patch("studio.workbench_gamepad.XInput") as pad:
        pad.return_value.devices.return_value = []
        check(tmp, Path(sys.argv[1]) if len(sys.argv) > 1 else None)
