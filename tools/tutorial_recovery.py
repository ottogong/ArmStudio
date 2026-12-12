"""使用真实 Windows 浮窗、系统最小化消息和同一个手柄面板录制找回操作。"""
from math import degrees
from pathlib import Path

from PySide6 import QtCore as C,QtGui as G,QtWidgets as W
from PySide6.QtTest import QTest


def record(host,film):
    from tools.render_v2_tutorials import events,wait_for,LEFT
    if W.QApplication.platformName()!="windows":
        raise ValueError("手柄最小化操作实录需要 --private-windows")
    from ctypes import WinDLL,wintypes
    user=WinDLL("user32",use_last_error=True)
    user.PostMessageW.argtypes=[wintypes.HWND,wintypes.UINT,wintypes.WPARAM,wintypes.LPARAM]
    user.IsIconic.argtypes=[wintypes.HWND]
    pad=host.show_tool("gamepad")
    wait_for(lambda:pad.isVisible() and not pad.embedded,"独立手柄窗")
    pad.resize(520,750)
    pad.show()
    pad.raise_()
    pad.activateWindow()
    QTest.qWait(130)
    film.layout(host.workspace.view,pad,split=.63)
    film.caption("V2   /   手柄窗口找回","浮动手柄窗可以单独最小化。这次用屏幕摇杆试一次。")
    film.point(pad.start_button)
    film.frames(2.1)
    film.click(pad.start_button)
    pad.frequency.stop()
    pad.poll()
    assert pad.jog.phase=="ready",pad.jog.phase
    stick=pad.keyboard
    center,r=stick.geometry_for(0)
    center=center.toPoint()
    at=center+C.QPoint(int(r*.72),-int(r*.13))
    film.caption("V2   /   点动","按住屏幕摇杆，J1 开始转动。")
    QTest.mousePress(stick,LEFT,pos=center)
    QTest.mouseMove(stick,at)
    for i in range(29):
        pad.poll()
        for _ in range(3):host.session.step()
        host._display()
        if i%2==0:
            film.point(stick,at,True)
            film.frame()
    assert pad.jog.phase=="active"
    active=host.session.joints()["J1"]["target"]
    film.frames(1.2)
    film.caption("V2   /   最小化浮窗","现在只最小化手柄浮窗，三维工作台仍然打开。")
    film.frames(1.8)
    assert user.PostMessageW(int(pad.winId()),0x0112,0xf020,0)
    wait_for(lambda:bool(user.IsIconic(int(pad.winId()))) and pad.jog.phase=="off","最小化释放")
    assert not user.IsIconic(int(host.winId()))
    held=host.session.joints()["J1"]["target"]
    QTest.qWait(420)
    assert held==host.session.joints()["J1"]["target"]
    host.viewport.dirty=True
    host._display()
    assert host.tip_drag.jog is None
    film.layout(host)
    film.caption("V2   /   找回原面板","点主窗口工具栏的「手柄面板」，可以把它收回三维视图旁。")
    button=next(b for b in host.findChildren(W.QToolButton) if b.defaultAction()==host.workspace.pad_action and b.isVisible())
    film.point(button)
    film.frames(2.3)
    film.click(button)
    wait_for(lambda:pad.embedded and host.gamepad_dock.contains(pad),"同一面板重新停靠")
    assert host.workbenches["gamepad"] is pad and pad.jog.phase=="off"
    # Finish the screen-stick gesture after returning to the same panel.
    QTest.mouseRelease(stick,LEFT,pos=center)
    events()
    host.viewport.dirty=True
    host._display()
    assert host.tip_drag.jog is None
    film.caption("V2   /   面板已找回","面板已经回来，点动保持关闭。松开使能、回中，再按启用。")
    film.poster=film.count
    film.point(pad.start_button)
    film.frames(2.6)
    film.click(pad.start_button)
    pad.poll()
    assert pad.jog.phase=="ready",pad.jog.phase
    film.caption("V2   /   已就绪","看到「已就绪」后，再操作摇杆。")
    film.frames(1.7)
    pad.release_control()
    action=host.findChild(G.QAction,"action_window_health")
    assert action and action.isEnabled()
    action.trigger()
    dialog=host.window_health.dialog
    wait_for(dialog.isVisible,"打开诊断工具")
    film.layout(dialog)
    film.caption("V2   /   如还会卡住","在「工具 → 手柄窗口响应诊断」点开始记录，再重复操作。")
    film.point(dialog.begin)
    film.frames(2.)
    film.click(dialog.begin)
    wait_for(lambda:host.window_health.path and host.window_health.path.is_file(),"开始本地记录")
    film.caption("V2   /   留下本地记录","复现后点结束记录，可以把报告留给排查。")
    film.point(dialog.end)
    film.frames(1.9)
    film.click(dialog.end)
    wait_for(lambda:host.window_health.process is None,"诊断已结束")
    path=Path(host.window_health.path)
    assert path.is_file() and path.stat().st_size>0
    film.frames(1.1)
    return dict(source="屏幕摇杆与真实 Qt 工作台",windows_message="WM_SYSCOMMAND/SC_MINIMIZE",
                controller_floating_minimized=True,main_stayed_visible=True,phase_while_minimized="off",
                same_panel_docked=True,rearm_phase="ready",hold_after_ms=420,
                j1_target_while_active_deg=degrees(active),j1_held_target_deg=degrees(held),
                diagnostic_created_and_finished=True,real_gamepad=False,real_robot=False)
