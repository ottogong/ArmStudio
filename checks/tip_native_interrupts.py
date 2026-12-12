"""测试原生 Windows 端点拖动与中途取消。窗口与消息只存在于独立桌面。"""
import argparse
import ctypes as ct
from ctypes import wintypes as wt
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import perf_counter
import traceback

HERE = Path(__file__).resolve()
ROOT = HERE.parents[1]
sys.path[:0] = [str(ROOT), str(HERE.parent)]


def exercise(folder):
    import numpy as np
    from PySide6 import QtCore as C, QtWidgets as W
    from PySide6.QtTest import QTest
    from studio.example_workspace import copy_template
    from studio.ui import MainWindow

    app = W.QApplication([])
    host = MainWindow(copy_template(ROOT / "examples/V2_J1_J2", folder / "临时装配"))
    host.physics_timer.stop()
    host.resize(1220, 770)
    host.show()
    host.workspace.select("observe")
    view = host.viewport
    drag = host.tip_drag
    user = ct.WinDLL("user32", use_last_error=True)
    hwnd = int(host.winId())
    user.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    user.GetCapture.restype = wt.HWND
    user.SetActiveWindow.argtypes = [wt.HWND]
    user.SetCapture.argtypes = [wt.HWND]
    user.SetFocus.argtypes = [wt.HWND]
    user.ShowWindow.argtypes = [wt.HWND, ct.c_int]
    user.IsIconic.argtypes = [wt.HWND]
    peer = W.QWidget()
    peer.setWindowTitle("测试用第二窗口")
    peer.resize(80, 65)
    peer.move(30, 35)
    peer.show()
    peer_hwnd = int(peer.winId())

    def refresh():
        app.processEvents()
        host._display()
        assert not host._render_failed

    def activate():
        user.SetActiveWindow(hwnd)
        user.SetFocus(hwnd)
        QTest.qWait(30)
        refresh()

    activate()
    dock = host.show_tool("cspace")
    table = host.show_tool("waypoints", draft=True)
    table.append_targets({"J1": .61, "J2": 1.56}, interval=.8)
    saved = host.project.root / "motions" / "原有路点.waypoints.json"
    assert table.save_path(saved), table.status.text()
    saved_bytes = saved.read_bytes()
    refresh()
    scale = host.devicePixelRatioF()
    counts = {}
    presses = []
    escape_releases = []
    delivery_ms = []
    class Listener(C.QObject):
        def eventFilter(self, obj, event):
            if obj is view or obj is host:
                key = event.type().name
                counts[key] = counts.get(key, 0) + 1
            if obj is view and event.type() == C.QEvent.MouseButtonPress and event.button() == C.Qt.LeftButton:
                presses.append((event.position().toPoint(), perf_counter()))
            if (event.type() == C.QEvent.KeyRelease and event.key() == C.Qt.Key_Escape and
                    isinstance(obj, W.QWidget) and obj.window() is host):
                escape_releases.append(perf_counter())
            return False
    listener = Listener()
    app.installEventFilter(listener)

    def pixel(point):
        x, y = view.tools.frame.project(point)
        local = C.QPoint(round(x * view.width()), round(y * view.height()))
        assert view.rect().contains(local), (local, view.size())
        return view.mapTo(host, local)

    def send(message, buttons, point, receiver=hwnd):
        if receiver == peer_hwnd:
            point = peer.mapFromGlobal(host.mapToGlobal(point))
        x, y = round(point.x() * scale), round(point.y() * scale)
        lparam = (x & 0xffff) | ((y & 0xffff) << 16)
        assert user.PostMessageW(receiver, message, buttons, lparam)
        QTest.qWait(10)

    def wait_delivery(receipts, previous, posted, diagnostic):
        while len(receipts) == previous and perf_counter() < posted + 1.5:
            QTest.qWait(5)
        assert len(receipts) > previous, (diagnostic, counts)
        return receipts[previous]

    def begin():
        activate()
        assert not drag.dragging and not drag.preview
        start = pixel(host.session.pose()["pos"])
        end = pixel(drag.arm.point(np.radians([47., 84.])))
        local = view.mapFrom(host, start)
        previous, posted = len(presses), perf_counter()
        send(0x201, 1, start)  # WM_LBUTTONDOWN / MK_LBUTTON
        # Win32 posts asynchronously. Under load the ten milliseconds in send() can
        # elapse before Qt dispatches this press to the viewport.
        delivered, when = wait_delivery(presses, previous, posted, ("视口未收到左键按下", start, local))
        assert len(presses) == previous + 1, ("视口未收到预期单次按下", start, local, counts)
        assert when - posted <= 1.5, ("视口按下分派超时", when - posted)
        assert delivered == local, ("按下位置不同", start, local, delivered)
        assert drag.dragging, ("按下已送达，端点未被拾取", start, delivered, view.geometry(), counts)
        delivery_ms.append(round((when - posted) * 1000, 2))
        for step in range(1, 8):
            send(0x200, 1, start + ((end - start) * (step / 7)))
        assert drag.dragging and drag.preview.valid, (drag.dragging, drag.preview)
        return end

    def signature():
        data = host.session.engine.data
        return (tuple(data.qpos), tuple(data.qvel), tuple(data.ctrl), host.session.clock,
                host.session.command_timestamp, host.session.trajectory_active,
                table.plan().points, table.dirty)

    failures = []
    results = {}
    def finish(name, end, *, must_cancel=True, interrupted=False, receiver=hwnd):
        before_up = dict(drag=drag.dragging, preview=bool(drag.preview),
                         host_capture=user.GetCapture() == hwnd)
        if interrupted and any(before_up.values()):
            failures.append(name + ": still owns gesture before release")
        send(0x202, 0, end, receiver)  # WM_LBUTTONUP
        refresh()
        confirm = (drag.go.isEnabled(), drag.save.isEnabled())
        results[name] = dict(before_release=before_up, after_release=dict(
            drag=drag.dragging, preview=bool(drag.preview), host_capture=user.GetCapture() == hwnd,
            move_enabled=confirm[0], store_enabled=confirm[1]))
        if (drag.dragging or bool(drag.preview) == must_cancel or user.GetCapture() == hwnd
                or confirm != (not must_cancel, not must_cancel)):
            failures.append(name)
        assert signature() == initial, (name, signature(), initial)
        assert saved.read_bytes() == saved_bytes, name
        drag.clear()

    try:
        activate()
        initial = signature()
        end = begin()
        finish("release_inside", end, must_cancel=False)
        end = begin()
        dock_point = dock.mapTo(host, dock.rect().center())
        assert not view.rect().contains(view.mapFrom(host, dock_point))
        send(0x200, 1, dock_point)
        finish("release_over_dock", dock_point)
        end = begin()
        send(0x200, 1, dock_point)
        send(0x200, 1, end)
        finish("reenter_then_release_inside", end, must_cancel=False)
        end = begin()
        outside = C.QPoint(-20, -20)
        send(0x200, 1, outside)
        finish("release_outside_window", outside)
        end = begin()
        previous, posted = len(escape_releases), perf_counter()
        assert user.PostMessageW(hwnd, 0x100, 0x1b, 1)
        assert user.PostMessageW(hwnd, 0x101, 0x1b, 0xc0000001)
        when = wait_delivery(escape_releases, previous, posted, "主窗口未收到 Esc 释放")
        assert when - posted <= 1.5, ("Esc 释放分派超时", when - posted)
        escape_delivery_ms = round(1000 * (when - posted), 2)
        finish("escape", end, interrupted=True)
        end = begin()
        user.SetActiveWindow(peer_hwnd)
        user.SetFocus(peer_hwnd)
        QTest.qWait(30)
        finish("activate_other_window", end, interrupted=True, receiver=peer_hwnd)
        end = begin()
        # Deliver the application's Win32 loss-of-activation notification without
        # sending the shell's global Alt+Tab keystroke to the user's input desktop.
        assert user.PostMessageW(hwnd, 0x001c, 0, 0)  # WM_ACTIVATEAPP(FALSE)
        QTest.qWait(20)
        finish("application_deactivated", end, interrupted=True, receiver=peer_hwnd)
        assert user.PostMessageW(hwnd, 0x001c, 1, 0)
        QTest.qWait(20)
        end = begin()
        user.ShowWindow(hwnd, 7)  # SW_SHOWMINNOACTIVE
        QTest.qWait(35)
        assert user.IsIconic(hwnd)
        user.ShowWindow(hwnd, 9)  # SW_RESTORE
        activate()
        finish("minimize_restore", end, interrupted=True)
        end = begin()
        # The menu action also works from a keyboard shortcut while the mouse is held.
        host.workspace.mode_actions["control"].trigger()
        refresh()
        finish("workspace_layout", end, interrupted=True)
        end = begin()
        host.select_node("base", "base")
        host.fields.widgets["pos"].setText("0.01 -0.15 0")
        previous = host.session
        host.apply_btn.click()
        refresh()
        assert previous is not host.session and host.project.data["base"]["pos"][0] == .01
        finish("apply_new_geometry", end, interrupted=True)
        end = begin()
        user.SetCapture(peer_hwnd)
        QTest.qWait(20)
        assert user.GetCapture() == peer_hwnd, "原窗口不应释放另一窗口拥有的捕获"
        finish("capture_transferred", end, interrupted=True, receiver=peer_hwnd)
        user.ReleaseCapture()
        end = begin()
        user.ReleaseCapture()
        QTest.qWait(20)
        finish("capture_lost_without_button_up", end, interrupted=True, receiver=peer_hwnd)
        end = begin()
        assert user.PostMessageW(hwnd, 0x001f, 0, 0)  # WM_CANCELMODE
        QTest.qWait(20)
        finish("native_cancel_mode", end, interrupted=True)
        # A new, ordinary press must work after every interrupted gesture.
        end = begin()
        finish("fresh_drag_after_interrupts", end, must_cancel=False)
        assert signature() == initial
        return dict(platform=app.platformName(), device_pixel_ratio=scale,
                    input="Win32 PostMessageW, SetActiveWindow/SetFocus, ShowWindow, SetCapture",
                    external_devices=False, cases=results, failures=failures, events=counts,
                    viewport_press_delivery_ms=delivery_ms, escape_key_delivery_ms=escape_delivery_ms,
                    live_clock_s=host.session.clock, preserved_waypoints=len(table.plan().points),
                    waypoint_file_identical=saved.read_bytes() == saved_bytes,
                    final_simulated_targets_rad={n: v["target"] for n, v in host.session.joints().items()},
                    command_timestamp=host.session.command_timestamp)
    finally:
        app.removeEventFilter(listener)
        peer.close()
        host.close()


def run():
    from portable_gui_launcher import PrivateDesktop
    with TemporaryDirectory(prefix="ArmStudio 端点中断 ") as name, PrivateDesktop() as desk:
        folder = Path(name)
        env = dict(os.environ, QT_QPA_PLATFORM="windows", QT_SCALE_FACTOR="1.5",
                   ARMSTUDIO_SETTINGS_DIR=str(folder / "设置"))
        desk.start(Path(sys.executable).with_name("pythonw.exe"),
                   ["-B", "-X", "utf8", HERE, "--worker", folder], folder, env)
        assert desk.kernel.WaitForSingleObject(desk.proc, 60000) == 0, desk.windows()
        desk.kernel.CloseHandle(desk.proc)
        desk.proc = None
        result = json.loads((folder / "result.json").read_bytes())
        assert "error" not in result, result
        return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    if args.worker:
        try:
            result = exercise(args.worker)
        except BaseException:
            result = dict(error=traceback.format_exc())
        (args.worker / "result.json").write_text(json.dumps(result), "utf8")
    else:
        result = run()
        output = json.dumps(result, indent=2, ensure_ascii=False)
        print(output)
        if args.report:
            args.report.write_text(output + "\n", "utf8")
        assert not result["failures"], result["failures"]
