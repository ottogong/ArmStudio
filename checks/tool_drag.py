"""只在测试窗口间验证工具落位。默认离屏，Windows 私有桌面可指定 QT_QPA_PLATFORM=windows。"""
import ctypes as ct
from ctypes import wintypes as wt
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from studio.tool_drag import ToolDrag


def native(drag, tool, other, point, calls):
    # 光标留在原位。只给本测试自己创建的两个 HWND 发送移动循环消息。
    send = ct.WinDLL("user32").SendMessageW
    send.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    send.restype = ct.c_ssize_t
    bounds = wt.RECT(10, 10, 240, 180)

    def cycle(widget, *messages):
        hwnd = int(widget.winId())
        send(hwnd, 0x0231, 0, 0)
        for msg in messages:
            if msg == 0x0216:
                send(hwnd, msg, 0, ct.addressof(bounds))
                widget.move(widget.pos() + C.QPoint(23, 15))
                assert drag.preview.isVisible() == (widget is tool)
            elif msg == 0x0214:
                send(hwnd, msg, 1, ct.addressof(bounds))
                widget.resize(230, 170)
            else:
                send(hwnd, msg, 0, 0)
        send(hwnd, 0x0232, 0, 0)
        assert not calls
        QTest.qWait(30)

    with patch.object(G.QCursor, "pos", return_value=point):
        cycle(other, 0x0216)
        cycle(tool)
        cycle(tool, 0x0214)
        cycle(tool, 0x0216, 0x001F)
        assert not calls
        cycle(tool, 0x0216)
        assert calls.pop()[2] == "center"
    print("Win32 HWND / WM_MOVING / WM_SIZING / WM_CANCELMODE OK")


def check():
    host = W.QMainWindow()
    board = W.QScrollArea()
    host.setCentralWidget(board)
    board.workspace = SimpleNamespace(mode="layout")
    board.host = host
    board.enlarged = None
    area = W.QFrame()
    board.setWidgetResizable(True)
    board.setWidget(area)
    board.leaves = lambda: [area]
    calls = []
    board.dock_tool = lambda *args: calls.append(args)
    host.resize(600, 420)
    host.show()
    tool, other = W.QMainWindow(host), W.QMainWindow(host)
    host.workbenches = {"planning": tool, "other": other}
    drag = ToolDrag(board)
    drag.watch(tool, "planning")
    for w in (tool, other):
        w.resize(210, 140)
        w.show()
    QTest.qWait(80)
    center = area.mapToGlobal(area.rect().center())
    origin = area.mapToGlobal(C.QPoint())
    outside = origin - C.QPoint(40, 40)
    x, y = center.x(), center.y()
    assert not drag.begin("other", center)
    for side, point in [("center", center), ("left", C.QPoint(origin.x()+9, y)),
                        ("right", C.QPoint(origin.x()+area.width()-9, y)), ("top", C.QPoint(x, origin.y()+9)),
                        ("bottom", C.QPoint(x, origin.y()+area.height()-9))]:
        assert drag.begin("planning", outside) and not drag.preview.isVisible()
        assert drag.move(C.QPointF(point)) and drag.preview.side == side and drag.preview.isVisible()
        assert not drag.preview.grab().isNull()
        assert drag.finish(point) and not calls
        QTest.qWait(20)
        assert calls.pop() == ("planning", area, side)
    assert drag.begin("planning", center)
    QTest.keyClick(tool, C.Qt.Key_Escape)
    assert not drag.finish(center)
    assert drag.begin("planning", center) and drag.finish(center)
    QTest.keyClick(tool, C.Qt.Key_Escape)
    QTest.qWait(20)
    assert not calls
    assert drag.begin("planning", center) and not drag.finish(outside)
    assert drag.begin("planning", center) and drag.finish(center)
    host.workbenches["planning"] = other
    QTest.qWait(20)
    assert not calls
    host.workbenches["planning"] = tool
    board.enlarged = area
    assert drag.begin("planning", origin+C.QPoint(3, 3)) and drag.preview.side == "center"
    drag.cancel()
    board.enlarged = None
    board.workspace.mode = "control"
    assert not drag.begin("planning", center)
    board.workspace.mode = "layout"
    if W.QApplication.platformName() == "windows":
        native(drag, tool, other, center, calls)
    tool.setParent(host, C.Qt.Widget)
    tool.show()
    assert not drag.begin("planning", center)
    host.close()
    host.deleteLater()
    QTest.qWait(20)
    print("5 drop zones / Escape / stale tool / floating only OK")


if __name__ == "__main__":
    app = W.QApplication([])
    app.setQuitOnLastWindowClosed(False)
    check()
