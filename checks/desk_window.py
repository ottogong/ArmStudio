"""V3.1 工作台验收。临时工作平面、实拍照片和模拟 USB 源，不打开任何物理设备。"""
import argparse
from copy import deepcopy
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from studio.block_sync import undo_blocks
from studio import __version__
from studio.desk_frame import read_edge
from studio.desk_window import SAMPLES, STALE
from studio.recent_projects import RecentProjects
from studio.region_layout import PRESETS
from studio.start_plane import desktop_project
from studio.ui import MainWindow


def wait(predicate, desk, timeout=15):
    end = monotonic()+timeout
    while not predicate():
        assert monotonic() < end, (desk.state.text(), desk.rates.text(), len(desk.presented))
        QTest.qWait(40)


def replay(desk, image, profile):
    # 替换进程入口，以同样的 Qt 管道运行正式检测与清洗，绝不打开摄像头。
    start = C.QProcess.start
    def mock(proc, program, args):
        assert "--usb" in args and "--hue-profile" in args and "studio.desk_cv.receiver" in args
        cmd = ["-B", "-u", str(ROOT / "checks/desk_cv_worker.py"), "--mock", str(profile)]
        if image:
            cmd.extend(["--image", str(image)])
        start(proc, program, cmd)
    with patch.object(C.QProcess, "start", mock):
        desk.start_btn.click()
    wait(lambda: "FPS" in desk.rates.text() and "CV —" not in desk.rates.text(), desk)
    assert "CPU" in desk.rates.text() and not desk.dynamic


def check(folder, image, captures):
    def capture(name):
        if captures:
            captures.mkdir(exist_ok=True, parents=True)
            assert w.grab().save(str(captures / (name + ".png")))

    os.environ["ARMSTUDIO_SETTINGS_DIR"] = str(folder)
    p = desktop_project(folder)
    disk = p.root / "project.json"
    baseline, scene = disk.read_bytes(), deepcopy(p.data["scene"])
    w = MainWindow(p, recent=RecentProjects(folder / "startup.json"))
    w.resize(1510, 925)
    w.workspace.select("layout")
    w.show()
    QTest.qWait(150)
    board = w.workspace.board
    assert f"ArmStudio V{__version__}" in w.windowTitle()
    w.findChild(G.QAction, "action_desk_cv").trigger()
    QTest.qWait(90)
    desk = w.workbenches["desk_cv"]
    assert not desk.isWindow() and desk.isVisible() and desk.proc is None
    board.load(PRESETS["视觉清洗与场景"])
    QTest.qWait(190)
    assert desk.isVisible() and w.viewport.isVisible() and not desk.snapshot.isEnabled()
    assert desk.source.currentData() == "usb"
    desk.source.setCurrentIndex(1)
    assert not desk.usb and desk.proc is None
    desk.source.setCurrentIndex(0)
    assert desk.usb and desk.proc is None
    assert desk.calibrate.isVisible() and desk.hue_btn.isVisible()
    assert desk.lens.isEnabled()
    cam = w.viewport.tools.snapshot()
    count = 0
    if image:
        desk.start(demo=True, image=image)
        wait(lambda: desk.proc is None, desk)
        wait(lambda: desk.presented, desk)
        count = len(desk.presented)
        assert desk.snapshot.isEnabled() and count == desk.grid.rowCount()
        assert desk.demo and desk.rates.isHidden() and w.project.data["scene"] == scene
        original = desk.presented
        for pane in (desk.feed, desk.view):
            QTest.mouseClick(pane, C.Qt.LeftButton)
            QTest.qWait(70)
            assert desk.focused is pane and not desk.grid.isVisible()
            QTest.mouseClick(pane, C.Qt.LeftButton)
            QTest.qWait(80)
            assert desk.focused is None and desk.grid.isVisible()
        w.session.start()
        desk.snapshot.click()
        assert w.project.data["scene"] == scene and desk.feedback.isVisible()
        w.session.pause()
        # 已收到但尚未绘制的下一帧不得进入场景。
        desk.rows = [dict(original[0], x_mm=177.)]
        desk.snapshot.click()
        synchronized = w.project.data["scene"][len(scene):]
        assert len(synchronized) == count, desk.feedback.text()
        for row, obj in zip(original, synchronized):
            assert obj["pos"] == [row["x_mm"]/1000, row["y_mm"]/1000, .025]
        desk.rows = list(original)
        assert w.viewport.tools.snapshot() == cam and desk.isVisible()
        assert w.workbenches["desk_cv"] is desk and disk.read_bytes() == baseline
        QTest.qWait(280)
        capture("desk-sync")
        undo_blocks(w)
        assert w.project.data["scene"] == scene
        assert desk.edge_select.currentData() == "8-9"
        desk.edge_select.setCurrentIndex(1)
        desk.edge_select.activated.emit(1)
        assert read_edge(w.project) == "7-10" and not desk.presented and not desk.snapshot.isEnabled()
        tag = desk.session.engine.data.body("tag_7").xpos
        assert abs(tag[0]-.22) < 1e-7 and abs(tag[1]+.02) < 1e-7, tag
        desk.start(demo=True, image=image)
        assert not desk.edge_select.isEnabled()
        wait(lambda: desk.proc is None and desk.presented, desk)
        assert len(desk.presented) == count
        for row in original:
            match = min((r for r in desk.presented if r["color"] == row["color"]),
                        key=lambda r: abs(row["x_mm"]+r["x_mm"]) + abs(300-row["y_mm"]-r["y_mm"]))
            assert abs(row["x_mm"]+match["x_mm"]) < .2 and abs(300-row["y_mm"]-match["y_mm"]) < .2
            assert abs((match["theta_deg"]-row["theta_deg"]+45) % 90-45) < .2
        desk.snapshot.click()
        assert len(w.project.data["scene"]) == len(scene)+count
        for row, obj in zip(desk.presented, w.project.data["scene"][len(scene):]):
            assert obj["pos"] == [row["x_mm"]/1000, row["y_mm"]/1000, .025]
        assert disk.read_bytes() == baseline
        undo_blocks(w)
        desk.edge_select.setCurrentIndex(0)
        desk.edge_select.activated.emit(0)
        assert read_edge(w.project) == "8-9" and not desk.presented
        print("Demo / zoom / guarded freeze / presented frame / undo OK", count)

    replay(desk, image, folder / "mock.json")
    if count:
        wait(lambda: len(desk.presented) == count and desk.presented[0]["samples"] >= 4, desk)
        assert desk.grid.rowCount() == count and not desk.demo
        assert all(0 < r["used"] < r["samples"] for r in desk.presented)
        assert desk.set_tcp_position(20, 80)
        wait(lambda: desk.dynamic, desk)
        wait(lambda: not desk.dynamic, desk)
        desk.snapshot.click()
        assert len(w.project.data["scene"]) == len(scene)+count and desk.proc
        QTest.qWait(350)
        capture("desk-live")
        undo_blocks(w)
        stamp = desk.presented_at
        desk.presented_at = monotonic()-STALE-.1
        desk.snapshot.click()
        assert "超时" in desk.feedback.text() and w.project.data["scene"] == scene
        desk.presented_at = stamp
        desk.relocate.click()
        assert not desk.snapshot.isEnabled() and not desk.presented
        wait(lambda: len(desk.presented) == count, desk)

    proc = desk.proc
    w.show_tool("desk_cv", floating=True)
    QTest.qWait(100)
    assert desk.isWindow() and desk.proc is proc
    target = board.find("view")
    point = target.mapToGlobal(C.QPoint(6, target.height()//2))
    assert board.drag.begin("desk_cv", point) and board.drag.finish(point)
    QTest.qWait(200)
    assert not desk.isWindow() and board.find("desk_cv") and desk.proc is proc
    assert proc.state() == C.QProcess.Running and not w._render_failed
    board.store.save("视觉", PRESETS["视觉清洗与场景"], board.panels)
    board.load(PRESETS["单一视图"])
    QTest.qWait(150)
    assert desk.proc is None and not desk.presented and not desk.snapshot.isEnabled()
    board.load(PRESETS["视觉清洗与场景"])
    assert desk.isVisible() and not desk.proc
    board.find("desk_cv").header.actions["close"].trigger()
    QTest.qWait(90)
    assert "desk_cv" not in w.workbenches and w.viewport.isVisible()
    assert w.close()
    QTest.qWait(70)
    assert disk.read_bytes() == baseline
    w = MainWindow(p, recent=RecentProjects(folder / "startup.json"))
    w.resize(1300, 810)
    w.workspace.select("layout")
    w.show()
    QTest.qWait(150)
    restored = w.workbenches["desk_cv"]
    assert restored.isVisible() and not restored.proc and not restored.presented
    w.show_tool("desk_cv", floating=True)
    assert restored.isWindow() and restored.close()
    board = w.workspace.board
    board.load(PRESETS["视觉清洗与场景"])
    QTest.qWait(100)
    reopened = w.workbenches["desk_cv"]
    assert reopened is not restored and reopened.ticker.isActive() and not reopened.proc
    assert w.close()
    QTest.qWait(80)
    print("Live replay / focus / floating / dock / hidden shutdown / layout restore OK")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", type=Path)
    parser.add_argument("--captures", type=Path)
    opts = parser.parse_args()
    image = opts.image.resolve() if opts.image else next((p for p in SAMPLES if p.exists()), None)
    app = W.QApplication([])
    app.setQuitOnLastWindowClosed(False)
    with TemporaryDirectory() as folder:
        check(Path(folder), image, opts.captures)
