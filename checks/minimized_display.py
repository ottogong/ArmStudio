"""在 Windows 私有桌面量主窗口的显示开销，同时保留真实 F5 / 物理推进。"""
import argparse
import ctypes as ct
from ctypes import wintypes as wt
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic, process_time
import traceback


HERE = Path(__file__).resolve()


def measure(root, work, seconds):
    sys.path.insert(0, str(root))
    from PySide6 import QtCore as C, QtTest as T, QtWidgets as W
    from studio.example_workspace import copy_template
    from studio.ui import MainWindow

    app = W.QApplication([])
    project = copy_template(root/"examples/V1_B125", work/"V1测试副本")
    entry = project.data["scripts"][0]
    counts = dict(display_ticks=0, display_state=0, readouts=0, frames=0)
    reading = False

    class Window(MainWindow):
        def _display(self):
            nonlocal reading
            counts["display_ticks"] += 1
            reading = True
            try:
                super()._display()
            finally:
                reading = False

        def _readouts(self, state):
            counts["readouts"] += 1
            super()._readouts(state)

    host = Window(project)
    state = host.session.state
    draw = host.viewport.draw_scene
    def counted_state():
        if reading:
            counts["display_state"] += 1
        return state()
    def counted_draw(*args, **kwargs):
        counts["frames"] += 1
        return draw(*args, **kwargs)
    host.session.state = counted_state
    host.viewport.draw_scene = counted_draw
    user = ct.WinDLL("user32")
    user.ShowWindow.argtypes = [wt.HWND, ct.c_int]
    user.IsIconic.argtypes = [wt.HWND]
    def minimize(widget, value=True):
        user.ShowWindow(int(widget.winId()), 6 if value else 9)
        wait(lambda: widget.isMinimized() == bool(user.IsIconic(int(widget.winId()))) == value)
    def wait(test, timeout=15):
        deadline = monotonic() + timeout
        while not test():
            assert monotonic() < deadline, "等待窗口或仿真超时"
            T.QTest.qWait(10)
    def dwell():
        # A normal Qt event loop lets Windows sleep between events; no polling during CPU metering.
        loop = C.QEventLoop()
        C.QTimer.singleShot(int(seconds*1000), loop, loop.quit)
        start, cpu, clock, before = monotonic(), process_time(), host.session.clock, counts.copy()
        loop.exec()
        return dict(wall_s=monotonic()-start, host_process_cpu_s=process_time()-cpu,
                    sim_advanced_s=host.session.clock-clock,
                    **{k: v-before[k] for k,v in counts.items()})
    host.show()
    try:
        wait(lambda: counts["frames"] > 0)
        pad = host.show_tool("gamepad")
        minimize(pad)
        host.session.start()
        wait(lambda: host.session.clock > .1)
        visible_reads = counts["display_state"]
        wait(lambda: counts["display_state"] > visible_reads and not host.isMinimized())
        # A minimized tool leaves independent, visible owner readouts and its 3D view active.
        minimize(host)
        T.QTest.qWait(120)
        hidden = dwell()
        assert hidden["frames"] == 0 and hidden["sim_advanced_s"] > seconds*.65
        before = counts["frames"]
        minimize(host, False)
        wait(lambda: counts["frames"] > before)
        host.teach_action.trigger()
        minimize(host)
        start = host.session.clock
        wait(lambda: host.session.clock >= start + .45)
        end = host.session.clock
        minimize(host,False)
        host.teach_action.trigger()
        recorded = [json.loads(s) for s in host.session.teach.last_record.read_bytes().splitlines()]
        hidden_teach = [r for r in recorded if r["event"] == "sample" and start < r["t"] < end]
        assert len(hidden_teach) >= 7 and all(r["sensors"] for r in hidden_teach)
        assert all(sensor["time"] >= start-.01 for r in hidden_teach for sensor in r["sensors"].values())
        host.session.reset()
        host.scripts.setCurrentIndex(host.scripts.findData(entry))
        host.script_clock.setChecked(False)
        editor = host.show_tool("editor")
        editor.activateWindow()
        editor.code.setFocus()
        T.QTest.qWait(150)
        T.QTest.keyClick(editor.code,C.Qt.Key_F5)
        assert host.runner.active
        minimize(host)
        T.QTest.qWait(100)
        t0 = host.session.clock
        wait(lambda: not host.runner.active, 35)
        assert host.isMinimized() and host.runner.last_result == "脚本完成", host.console.toPlainText()
        records = [json.loads(s) for s in host.runner.last_record.read_bytes().splitlines()]
        assert records[0]["entry_script"] == entry and records[-1]["result"] == "脚本完成"
        samples = [r for r in records if r["event"]=="sample"]
        assert max(r["t"] for r in samples) > 5 and len(samples)>60
        assert host.session.clock-t0 > 3
        frames = counts["frames"]
        minimize(host,False)
        wait(lambda: counts["frames"] > frames)
        assert f"{host._last_clock:.3f} s" in host.clock_text.text() and host.run_btn.command.isEnabled()
        assert not host.abort_btn.command.isEnabled()
        assert not host.viewport.image.isNull()
        return dict(qt_platform=app.platformName(), project=project.data["name"], hardware=False,
                    owner_visible_with_minimized_pad_updated=True, hidden=hidden,
                    teach_samples_while_hidden=len(hidden_teach), simulated_sensors=sorted(hidden_teach[-1]["sensors"]),
                    f5_hidden=dict(script=entry, record_samples=len(samples), final_sim_s=host.session.clock,
                                   recovered_frame_s=host._last_clock, label=host.clock_text.text()))
    finally:
        host.close()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--app-root",type=Path,default=HERE.parents[1])
    p.add_argument("--seconds",type=float,default=10)
    p.add_argument("--baseline",action="store_true",help="对旧程序只记录显示次数")
    p.add_argument("--report",type=Path)
    p.add_argument("--worker",type=Path,help=argparse.SUPPRESS)
    a = p.parse_args()
    root = a.app_root.resolve()
    if a.worker:
        try:
            result=measure(root,a.worker,a.seconds)
        except BaseException:
            result=dict(error=traceback.format_exc())
        (a.worker/"result.json").write_text(json.dumps(result,ensure_ascii=False),"utf8")
        return
    from portable_gui_launcher import PrivateDesktop
    if a.seconds <= 0:
        p.error("--seconds 需为正数")
    with TemporaryDirectory(prefix="V1窗口读数 ") as d, PrivateDesktop() as desk:
        work = Path(d)
        py = root/"runtime/pythonw.exe"
        if not py.exists():
            py = Path(sys.executable).with_name("pythonw.exe")
        desk.start(py,["-B","-X","utf8",HERE,"--app-root",root,"--worker",work,"--seconds",str(a.seconds)],
                   work,dict(os.environ,QT_QPA_PLATFORM="windows",ARMSTUDIO_SETTINGS_DIR=str(work/"个人设置")))
        assert desk.kernel.WaitForSingleObject(desk.proc, int((a.seconds+70)*1000))==0, "私有桌面进程超时"
        result=json.loads((work/"result.json").read_bytes())
    assert "error" not in result, result.get("error")
    if not a.baseline:
        assert result["hidden"]["display_state"] == result["hidden"]["readouts"] == 0, result
    output=json.dumps(result,ensure_ascii=False,indent=2)
    if a.report:
        a.report.write_text(output+"\n","utf8")
    print(output)


if __name__ == "__main__":
    main()
