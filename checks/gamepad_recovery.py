"""私有 Windows 桌面上的双窗口找回、会话通知和诊断报告检查。"""
import argparse
import ctypes
from ctypes import wintypes
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic
import traceback
from unittest.mock import patch


HERE = Path(__file__).resolve()
ROOT = HERE.parents[1]


def exercise(folder):
    sys.path[:0] = [str(ROOT), str(HERE.parent)]
    from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
    from PySide6.QtTest import QTest
    from gamepad_stress import VirtualDLL
    from studio.example_workspace import copy_template
    from studio.gamepad import XInput
    from studio.ui import MainWindow

    def until(test, label, seconds=5):
        end = monotonic() + seconds
        while monotonic() < end:
            QTest.qWait(18)
            if test():
                return
        raise TimeoutError(label)

    app = W.QApplication([])
    user = ctypes.WinDLL("user32", use_last_error=True)
    user.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user.IsIconic.argtypes = [wintypes.HWND]
    user.SetActiveWindow.argtypes = [wintypes.HWND]
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    session = wintypes.DWORD()
    assert kernel.ProcessIdToSessionId(os.getpid(), ctypes.byref(session))

    def message(window, number, wparam, lparam=0):
        assert user.PostMessageW(int(window.winId()), number, wparam, lparam)

    def iconic(window):
        return bool(user.IsIconic(int(window.winId())))

    def system_command(window, minimize):
        message(window, 0x0112, 0xf020 if minimize else 0xf120)
        until(lambda: iconic(window) == minimize, "SC_MINIMIZE / SC_RESTORE")

    virtual = VirtualDLL()
    with patch.object(XInput, "__init__", lambda self: setattr(self, "dll", virtual)):
        project = copy_template(ROOT/"examples/V2_J1_J2/project.json", folder/"临时 V2")
        host = MainWindow(project)
        try:
            host.show()
            pad = host.show_tool("gamepad")
            until(lambda: host._last_clock is not None, "初次三维呈现")
            QTest.qWait(300)
            health = host.window_health
            diagnostic = host.findChild(G.QAction, "action_window_health")
            diagnostic.trigger()
            panel = health.dialog
            panel.begin.click()
            phases = {}
            def mark(name):
                phases[name] = round(monotonic()-health.origin, 3)
            until(lambda: health.path and health.path.exists(), "独立观察进程")
            mark("diagnostic_hidden")
            panel.hide()
            host.show_tool("gamepad")
            QTest.qWait(160)
            pad.source.setCurrentIndex(pad.source.findData(virtual.slot))

            def goal():
                return host.session.joints()["J1"]["target"]

            def move():
                virtual.set()
                pad.start_button.click()
                until(lambda: pad.jog.phase == "ready", "回中")
                initial = goal()
                virtual.set(20000, 0, True)
                until(lambda: pad.jog.phase == "active" and abs(goal()-initial) > .004, "点动")

            move()
            user.SetActiveWindow(int(host.winId()))
            until(lambda: pad.jog.phase == "off", "切到主窗释放")
            held = goal()
            user.SetActiveWindow(int(pad.winId()))
            QTest.qWait(150)
            assert goal() == held and pad.jog.phase == "off"
            move()
            mark("minimize_gamepad")
            system_command(pad, True)
            until(lambda: pad.jog.phase == "off", "手柄最小化释放")
            held = goal()
            assert not iconic(host)
            QTest.qWait(480)
            mark("restore_gamepad")
            system_command(pad, False)
            assert not iconic(host) and goal() == held
            pad.start_button.click()
            QTest.qWait(150)
            held_after_arm = goal()
            assert pad.jog.phase == "neutral"
            QTest.qWait(200)
            assert goal() == held_after_arm
            virtual.set()
            until(lambda: pad.jog.phase == "ready", "恢复后回中")
            virtual.set(20000, 0, True)
            until(lambda: pad.jog.phase == "active", "重新点动")

            mark("minimize_main")
            system_command(host, True)
            until(lambda: pad.jog.phase == "off", "主窗口最小化释放")
            held = goal()
            QTest.qWait(480)
            mark("restore_main")
            system_command(host, False)
            assert goal() == held
            host.show_tool("gamepad")
            system_command(pad, True)
            toolbar_button = next(b for b in host.findChildren(W.QToolButton)
                                  if b.defaultAction() == host.workspace.pad_action and b.isVisible())
            mark("toolbar_dock")
            QTest.mouseClick(toolbar_button, C.Qt.MouseButton.LeftButton)
            until(lambda: pad.embedded and host.gamepad_dock.contains(pad), "单击找回同一面板")
            assert pad.jog.phase == "off"
            move()

            # Post to this process only. The Windows session itself remains untouched.
            receiver = getattr(health, "session_watch", None) or host
            message(receiver, 0x02b1, 7, session.value)
            QTest.qWait(120)
            lock_phase = pad.jog.phase
            then = goal()
            QTest.qWait(430)
            delta = abs(goal()-then)
            if lock_phase != "off":  # Keep pre-fix measurements usable.
                pad.release_control()
            locked_button = not pad.start_button.isEnabled()
            pad.arm()
            locked_rearm = pad.jog.phase
            if locked_rearm != "off":
                pad.release_control()
            message(receiver, 0x02b1, 8, session.value)
            QTest.qWait(450)
            assert pad.jog.phase == "off" and pad.start_button.isEnabled()
            pad.start_button.click()
            QTest.qWait(100)
            assert pad.jog.phase == "neutral"
            virtual.set()
            until(lambda: pad.jog.phase == "ready", "解锁后手动回中")
            pad.release_control()

            # A short pair between monitor beats must also survive in the event log.
            message(receiver, 0x02b1, 7, session.value)
            message(receiver, 0x02b1, 8, session.value)
            QTest.qWait(100)
            assert pad.jog.phase == "off"
            diagnostic.trigger()
            report = health.path
            pid = health.process.processId()
            system_command(panel, True)
            diagnostic.trigger()
            QTest.qWait(250)
            recovered = not iconic(panel)
            if not recovered:
                system_command(panel, False)
            assert health.process.processId() == pid and health.path == report
            panel.end.click()
            until(lambda: health.process is None, "报告收尾")
            rows = [json.loads(line) for line in report.read_bytes().splitlines()]
            assert rows[-1]["event"] == "end" and rows[-1]["reason"] == "user"
            samples = [r for r in rows if r["event"] == "sample"]
            seen_pad_only = any(r["windows"].get("gamepad", {}).get("minimized")
                                and not r["windows"]["main"]["minimized"] for r in samples)
            assert seen_pad_only and any(r["windows"]["main"]["minimized"] for r in samples)
            diagnostic.trigger()
            assert panel.file.text() == str(report) and "独立手柄" in panel.info.toPlainText()
            probes = rows[-1]["summary"]
            assert all(p["probes"] for p in probes.values()), probes
            timeouts = [(r["elapsed_s"], name, p["ms"], r["layout"]) for r in samples
                        for name, p in r["windows"].items() if not p["responded"]]
            assert samples[-1]["windows"]["main"]["responded"]
            return dict(qt=app.platformName(), dpr=host.devicePixelRatioF(), input="软件 XInput",
                        gamepad_sha256=sha256((ROOT/"studio/workbench_gamepad.py").read_bytes()).hexdigest(),
                        native_restore="定向 WM_SYSCOMMAND / SC_RESTORE，未操作 Explorer",
                        lock_test="仅对私有桌面的测试 HWND 发送 WM_WTSSESSION_CHANGE",
                        pad_minimized_while_main_visible=seen_pad_only, main_minimized=True,
                        switching_focus_released_and_held=True,
                        native_restore_requires_neutral=True, toolbar_recovered_same_pad=True,
                        lock_phase=lock_phase, locked_goal_change_rad=delta, locked_start_disabled=locked_button,
                        rearm_while_locked=locked_rearm, unlock_requires_manual_enable_and_neutral=True,
                        diagnostics_restored_from_menu=recovered, same_report_and_helper=True,
                        wts_registered=getattr(receiver, "registered", False),
                        report_events=[r["state"] for r in rows if r["event"] == "session"],
                        report_session_states=sorted({r["session_lock"] for r in samples if r.get("session_lock")}),
                        native_probes=probes, timeout_observations=timeouts, actions_after_record_start_s=phases)
        finally:
            host.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--measure-only", action="store_true", help="记录修前行为")
    args = parser.parse_args()
    if args.worker:
        try:
            (args.worker/"result.json").write_text(json.dumps(exercise(args.worker)), "utf8")
        except BaseException:
            (args.worker/"error.txt").write_text(traceback.format_exc(), "utf8")
            raise
    else:
        from portable_gui_launcher import PrivateDesktop
        with TemporaryDirectory(prefix="手柄原生找回 ") as temp, PrivateDesktop() as desk:
            folder = Path(temp)
            env = dict(os.environ, ARMSTUDIO_SETTINGS_DIR=str(folder/"设置"), QT_QPA_PLATFORM="windows",
                       QT_SCALE_FACTOR="1.5")
            desk.start(Path(sys.executable).with_name("pythonw.exe"),
                       ["-B", "-X", "utf8", HERE, "--worker", folder], folder, env)
            assert desk.kernel.WaitForSingleObject(desk.proc, 65000) == 0, "私有桌面检查超时"
            error = folder/"error.txt"
            code = wintypes.DWORD()
            desk.kernel.GetExitCodeProcess(desk.proc, ctypes.byref(code))
            assert not error.exists() and code.value == 0, error.read_text("utf8") if error.exists() else code.value
            result = json.loads((folder/"result.json").read_bytes())
        if args.report:
            args.report.write_text(json.dumps(result, ensure_ascii=False, indent=2)+"\n", "utf8")
        print(json.dumps(result, ensure_ascii=True))
        if not args.measure_only:
            assert result["diagnostics_restored_from_menu"] and result["lock_phase"] == "off"
            assert result["locked_goal_change_rad"] == 0 and result["locked_start_disabled"]
            assert result["rearm_while_locked"] == "off"
            assert result["wts_registered"] and result["report_events"] == ["locked", "unlocked"]*2
            assert {"locked", "unlocked"}.issubset(result["report_session_states"])
