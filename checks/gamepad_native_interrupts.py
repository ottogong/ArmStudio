"""真实 Windows 独立桌面：从外进程测量软件 XInput、构型计算、录制与 F5 争用时的消息响应。"""
import argparse
import ctypes as ct
from ctypes import wintypes as wt
import json
from hashlib import sha256
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic, perf_counter_ns, sleep
import traceback

HERE=Path(__file__).resolve()
ROOT=HERE.parents[1]


def worker(channel,root):
    sys.path[:0]=[str(root),str(HERE.parent)]
    from PySide6 import QtCore as C,QtGui as G,QtWidgets as W
    from PySide6.QtTest import QTest
    from unittest.mock import patch
    from studio.example_workspace import copy_template
    from studio.gamepad import XInput
    from studio.gamepad_exchange import MAX_BYTES, Snapshot, SnapshotReader, read_snapshot_bytes
    from studio.gamepad_tape import read_take
    from studio.ui import MainWindow
    from gamepad_minimize import put
    from gamepad_stress import VirtualDLL

    # Never call the machine's XInput DLL. Production decode, monitor, Jog and MuJoCo stay in the path.
    virtual=VirtualDLL()
    fixture=patch.object(XInput,"__init__",lambda self:setattr(self,"dll",virtual))
    fixture.start()
    app=W.QApplication([])
    project=copy_template(root/"examples/V2_J1_J2/project.json",channel/"临时裸臂")
    script=project.root/"scripts"/"控制权.py"
    script.write_text("import time\narm.set_target('J1', 0.74)\ntime.sleep(1.3)\narm.wait(0.08)\nprint('接管完成')\n",encoding="utf8")
    project.data["scripts"].append("scripts/控制权.py")
    project.save()
    host=MainWindow(project)
    host.show()
    u=ct.WinDLL("user32",use_last_error=True)
    u.PostMessageW.argtypes=[wt.HWND,wt.UINT,wt.WPARAM,wt.LPARAM]
    u.ShowWindow.argtypes=[wt.HWND,ct.c_int]
    u.SendMessageW.argtypes=[wt.HWND,wt.UINT,wt.WPARAM,wt.LPARAM]
    u.GetWindowRect.argtypes=[wt.HWND,ct.POINTER(wt.RECT)]
    u.IsIconic.argtypes=[wt.HWND]
    out=dict(backend=app.platformName(),dpr=host.devicePixelRatioF(),input="XInputGetState 软件夹具",
             gamepad_source_sha256=sha256((root/"studio/workbench_gamepad.py").read_bytes()).hexdigest(),
             desktop_shell="私有桌面使用 SW_SHOWMINNOACTIVE；不调用 Explorer 或系统 Win+D 热键",
             faults=[])
    def check(ok,reason):
        if not ok:
            out["faults"].append(reason)
    def wait(test,label,seconds=5):
        end=monotonic()+seconds
        while monotonic()<end:
            if value:=test():
                return value
            QTest.qWait(18)
        raise TimeoutError(label)
    def stage(name,pad=None):
        put(channel/"stage.json",dict(name=name,host=int(host.winId()),pad=int(pad.winId()) if pad else 0))
    def minimize(widget,restore=False):
        hwnd=int(widget.winId())
        if restore:
            u.PostMessageW(hwnd,0x112,0xf120,0)
        else:
            u.ShowWindow(hwnd,7)  # SW_SHOWMINNOACTIVE. Only this private HWND is affected.
        wait(lambda:bool(u.IsIconic(hwnd)) != restore,"Windows 最小化/恢复")
    def probe():
        pad=None
        try:
            host.workspace.select("observe")
            space=host.show_tool("cspace")
            space.demo.click()
            pad=host.show_tool("gamepad")
            stage("XInput 与界面",pad)
            wait(lambda:pad.isVisible() and space.line,"初始窗口")
            pad.source.setCurrentIndex(pad.source.findData(virtual.slot))
            pad.monitor_toggle.setChecked(True)
            pad.view_button.setChecked(True)
            tape=pad.monitor.tape
            QTest.qWait(350)
            wait(lambda:tape.record.isEnabled() and tape.latest,"等待监视器")
            # An explicitly started input recording continues while visible, without requiring Jog.
            tape.record.click()
            assert tape.recorder, (tape.note.text(),pad.monitor.source_label.text())
            virtual.set(19000,0,True)
            QTest.qWait(220)
            minimize(pad)
            rec=tape.recorder
            assert rec
            before=len(rec.frames)
            QTest.qWait(280)
            out["explicit_record_frames_added_hidden"]=len(rec.frames)-before
            check(tape.recorder is rec and len(rec.frames)>before,"显式输入录制在最小化时发生断流")
            host.show_tool("gamepad")
            wait(lambda:not pad.isMinimized(),"找回录制窗口")
            virtual.set()
            QTest.qWait(155)
            tape.record.click()
            assert tape.last_path,(tape.note.text(),pad.monitor.source_label.text())
            saved=read_take(tape.last_path)
            out["record_frames"]=len(saved["frames"])
            assert any(f[2] for f in saved["frames"]), saved
            pad.start_button.click()
            wait(lambda:pad.jog.phase=="ready","等待回中接管")
            virtual.set(23000,0,True)
            wait(lambda:pad.jog.phase=="active","XInput 未接管")
            stage("独立手柄最小化",pad)
            minimize(pad)
            QTest.qWait(100)
            first=virtual.calls
            goal=host.session.joints()["J1"]["target"]
            QTest.qWait(320)
            out["hidden_tool_idle_XInput_reads"]=virtual.calls-first
            out["hidden_tool_monitor_timer"]=pad.observer_timer.isActive()
            check(virtual.calls==first,"只读监视闲置时，最小化手柄窗口仍轮询 XInput")
            check(not pad.observer_timer.isActive(),"独立手柄的闲置监视计时器仍在运行")
            check(pad.jog.phase=="off" and host.session.joints()["J1"]["target"]==goal,"最小化留下运动目标")
            host.show_tool("gamepad")
            wait(lambda:not pad.isMinimized(),"菜单唤回")
            wait(lambda:virtual.calls>first,"监视未恢复")
            pad.start_button.click()
            QTest.qWait(105)
            check(pad.jog.phase=="neutral","恢复时按住使能可越过回中")
            virtual.set()
            wait(lambda:pad.jog.phase=="ready","恢复后重新回中")
            virtual.set(16000,0,True)
            wait(lambda:pad.jog.phase=="active","恢复后无法点动")
            stage("构型计算与所有者最小化",pad)
            space.map_btn.click()
            future=space.future
            stop=space.stop
            assert future is not None
            space.replay.click()
            pending=not future.done()
            minimize(host)
            QTest.qWait(100)
            before=virtual.calls
            QTest.qWait(290)
            out["hidden_owner_idle_XInput_reads"]=virtual.calls-before
            out["hidden_owner_monitor_timer"]=pad.observer_timer.isActive()
            check(virtual.calls==before,"所有者已最小化，闲置的手柄监视仍读设备")
            check(not pad.observer_timer.isActive(),"所有者已最小化，闲置监视计时器仍在运行")
            out["grid_in_flight_at_interrupt"]=pending
            out["grid_cancelled_on_hide"]=stop.is_set()
            out["grid_player_paused"]=space.play_started is None
            check(not pending or stop.is_set() or future.done(),"后台构型计算在隐藏后未响应")
            check(space.play_started is None,"隐藏时仍在播放构型")
            check(pad.jog.phase=="off","所有者最小化未释放点动")
            minimize(host,True)
            host.show_tool("gamepad")
            # DPI notification goes to the genuine Qt HWND with a live suggested rectangle.
            rect=wt.RECT()
            u.GetWindowRect(int(pad.winId()),ct.byref(rect))
            for dpi in (192,144):
                u.SendMessageW(int(pad.winId()),0x2e0,dpi|(dpi<<16),ct.addressof(rect))
                QTest.qWait(50)
            out["dpi_message"]="WM_DPICHANGED 192、144；私有桌面 150% 缩放，未切换物理显示器"
            pad.release_control()
            virtual.set()
            # Real QProcess replays the recorded file; the consumer is the real snapshot reader.
            stage("录像发布进程与隐藏关闭",pad)
            tape.files.setCurrentIndex(tape.files.findData(str(tape.last_path)))
            tape.play.click()
            wait(lambda:tape.process and tape.output.is_file(),"发布进程未启动")
            proc=tape.process
            out["replay_pid"]=int(proc.processId())
            out["publisher_output"]=tape.output.name
            reader=SnapshotReader(tape.output)
            wait(lambda:reader.read().session,"发布首帧")
            pad.start_button.click()
            wait(lambda:pad.jog.phase=="ready","回放中立准备")
            wait(lambda:reader.read().enable and pad.jog.phase=="active","录像使能帧未驱动点动")
            active_packet=reader.previous
            out["replay_moving_at_interrupt"]=True
            minimize(pad)
            QTest.qWait(100)
            check(pad.jog.phase=="off","回放中最小化留下点动占用")
            pad.close()
            wait(lambda:tape.process is None,"关闭后录像发布进程残留")
            # The diagnostic intentionally did not poll during minimize and close.
            # Inspect the terminated publisher's saved final record without treating it as a live heartbeat.
            raw=read_snapshot_bytes(tape.output,MAX_BYTES)
            assert len(raw)<=MAX_BYTES
            last=Snapshot(**json.loads(raw))
            check(last.schema==active_packet.schema and last.session==active_packet.session
                  and last.seq>active_packet.seq and last.mono_ns>active_packet.mono_ns,"末帧不属于刚才关闭的发布器")
            out["final_record_after_publisher_exit"]={"session":last.session,"seq":last.seq,"last_active_seq":active_packet.seq}
            check(last.enable is False and isinstance(last.axes,dict) and not any(last.axes.values()),"关闭发布器后的末帧没有回中")
            pad=host.show_tool("gamepad")
            stage("重开与 F5",pad)
            check(not pad.monitor.tape.process and pad.jog.phase=="off","重开仍持有上次运动/发布器")
            virtual.set()
            pad.source.setCurrentIndex(pad.source.findData(virtual.slot))
            pad.start_button.click()
            wait(lambda:pad.jog.phase=="ready","重开后重新接管")
            virtual.set(21000,0,True)
            wait(lambda:pad.jog.phase=="active","重开后 XInput 点动")
            host.scripts.setCurrentIndex(host.scripts.findData("scripts/控制权.py"))
            editor=host.show_tool("editor")
            editor.open_path(script)
            editor.activateWindow()
            editor.code.setFocus()
            QTest.qWait(80)
            QTest.keyClick(editor.code,C.Qt.Key_F5)
            wait(lambda:host.runner.active,"F5 未启动真实脚本")
            wait(lambda:host.session.joints()["J1"]["target"]==.74,"脚本目标未下发")
            stage("F5 运行时最小化与恢复",pad)
            space.show()
            if space.future:
                space.cancel_map()
            space.make_grid()
            during_script=space.future
            assert during_script is not None
            out["grid_pending_during_F5"]=not during_script.done()
            minimize(host)
            QTest.qWait(190)
            check(pad.jog.phase=="off" and host.session.joints()["J1"]["target"]==.74,"F5 隐藏时旧输入抢回目标")
            minimize(host,True)
            wait(lambda:not host.runner.active,"F5 未完成")
            check(host.runner.last_result=="脚本完成" and host.session.joints()["J1"]["target"]==.74,
                  "脚本结束姿态被手柄改写")
            out["script_result"]=host.runner.last_result
            out["script_final_target_rad"]=host.session.joints()["J1"]["target"]
            stage("关闭剩余构型任务")
            space.show()
            if space.future:
                space.cancel_map()
            space.make_grid()
            last_job=space.future
            assert last_job
            host.close()
            wait(lambda:last_job.done(),"关闭主窗口构型任务未退出")
            out["last_grid_finished"]=last_job.done()
        except BaseException:
            out["error"]=traceback.format_exc()
        finally:
            put(channel/"result.json",out)
            host.close()
            fixture.stop()
            app.quit()
    C.QTimer.singleShot(100,probe)
    return app.exec()


def verify(root):
    from gamepad_minimize import observing_desktop
    from portable_gui_launcher import PrivateDesktop
    from portable_cspace_entry import job_for
    with TemporaryDirectory(prefix="ArmStudio 私有桌面中断 ") as folder, PrivateDesktop() as desk, observing_desktop(desk):
        path=Path(folder)
        env=dict(os.environ,ARMSTUDIO_SETTINGS_DIR=str(path/"隔离设置"),QT_QPA_PLATFORM="windows",QT_SCALE_FACTOR="1.5")
        desk.start(Path(sys.executable).with_name("pythonw.exe"),
                   ["-B","-X","utf8",HERE,"--worker",path,"--app-root",root],path,env)
        job=job_for(desk.kernel,desk.proc)
        try:
            user=desk.user
            user.SendMessageTimeoutW.argtypes=[wt.HWND,wt.UINT,wt.WPARAM,wt.LPARAM,wt.UINT,wt.UINT,
                                              ct.POINTER(ct.c_size_t)]
            user.IsWindow.argtypes=[wt.HWND]
            samples={}
            timeout=monotonic()+70
            while not (path/"result.json").exists() and monotonic()<timeout:
                info=path/"stage.json"
                if info.exists():
                    stage=json.loads(info.read_bytes())
                    for key in ("host","pad"):
                        hwnd=stage[key]
                        if not hwnd or not user.IsWindow(hwnd):
                            continue
                        start=perf_counter_ns()
                        ok=user.SendMessageTimeoutW(hwnd,0,0,0,2,1800,ct.byref(ct.c_size_t()))
                        delay=(perf_counter_ns()-start)/1e6
                        if not ok and user.IsWindow(hwnd):
                            raise TimeoutError((stage["name"],key,round(delay,2)))
                        if ok:
                            samples.setdefault(stage["name"],[]).append(delay)
                sleep(.018)
            if not (path/"result.json").exists():
                raise TimeoutError("测试窗口未返回")
            result=json.loads((path/"result.json").read_bytes())
            result["WM_NULL_by_activity"]={k:dict(probes=len(v),max_ms=round(max(v),3)) for k,v in samples.items()}
            if not samples:
                raise AssertionError("没有收到原生窗口心跳")
            assert desk.kernel.WaitForSingleObject(desk.proc,12000)==0, "私有进程未退出"
            return result
        finally:
            desk.kernel.CloseHandle(job)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--app-root",type=Path,default=ROOT)
    p.add_argument("--report",type=Path)
    p.add_argument("--worker",type=Path,help=argparse.SUPPRESS)
    args=p.parse_args()
    if args.worker:
        sys.exit(worker(args.worker,args.app_root.resolve()))
    data=verify(args.app_root.resolve())
    if args.report:
        args.report.parent.mkdir(parents=True,exist_ok=True)
        args.report.write_text(json.dumps(data,indent=2,ensure_ascii=False)+"\n",encoding="utf8")
    print(json.dumps(data,ensure_ascii=True))
    sys.exit(1 if data.get("error") or data["faults"] else 0)
