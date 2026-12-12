"""Windows 同一工作台连续运行、调试、示教、长仿真与进程清理验收。"""
import argparse
from collections import Counter
import ctypes as ct
from ctypes import wintypes as wt
import gc
import json
from multiprocessing import active_children
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import threading
from time import monotonic

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
from desktop import await_condition
from studio.project import Project
from studio.teach_keyframes import Recording
from studio.ui import MainWindow
from studio.workbench_teach import TeachExportDialog


PROGRAMS = {
    "短轨迹": 'arm.trajectory([(.05, {"J1": .64, "J2": 1.4})])\nprint("动作完成")\n',
    "报错": 'arm.wait(.02)\nraise RuntimeError("预期的试验错误")\n',
    "中止": 'print("进入循环")\nwhile True:\n    pass\n',
    "等待输入": 'value = input("等候中止")\n',
    "输入与断点": ('value = input("目标角")\nangle = float(value)\narm.set_target("J1", angle)\n'
                    'arm.wait(.04)\nprint("收到角度", angle)\n'),
}


class Memory(ct.Structure):
    _fields_ = [("cb", wt.DWORD), ("faults", wt.DWORD)] + [
        (name, ct.c_size_t) for name in ("peak", "current", "paged_peak", "paged", "nonpaged_peak",
                                      "nonpaged", "commit", "commit_peak", "private")]


def resources():
    """同一 PID 的工作集、专用提交量、内核句柄与 Qt 控件。先排空 Qt 延迟删除。"""
    C.QCoreApplication.sendPostedEvents(None, C.QEvent.DeferredDelete)
    QTest.qWait(60)
    gc.collect()
    C.QCoreApplication.sendPostedEvents(None, C.QEvent.DeferredDelete)
    proc = wt.HANDLE(-1)
    mem = Memory(cb=ct.sizeof(Memory))
    handles = wt.DWORD()
    if not ct.windll.psapi.GetProcessMemoryInfo(proc, ct.byref(mem), mem.cb):
        raise ct.WinError()
    if not ct.windll.kernel32.GetProcessHandleCount(proc, ct.byref(handles)):
        raise ct.WinError()
    return dict(working_set_mib=round(mem.current/1048576, 2),
                peak_working_set_mib=round(mem.peak/1048576, 2),
                private_mib=round(mem.private/1048576, 2), handles=handles.value,
                user=ct.windll.user32.GetGuiResources(proc, 1), gdi=ct.windll.user32.GetGuiResources(proc, 0),
                qt_widgets=len(W.QApplication.allWidgets()), python_threads=threading.active_count(),
                children=len(active_children()))


class Exercise:
    def __init__(self, project, seconds):
        self.project = project
        self.host = MainWindow(project)
        self.host.show()
        self.host.resize(1130, 700)
        self.host.script_clock.setChecked(True)
        self.editor = self.host.show_tool("editor")
        self.s = self.host.session
        self.runner = self.host.runner
        self.worker = None
        self.outcomes = Counter()
        self.paths = set()
        self.switches = 0
        self.recordings = 0
        self.seconds = seconds
        programs = dict(PROGRAMS)
        programs["长仿真"] = (f"for i in range({seconds}):\n"
            '    arm.set_target("J1", .5 if i % 2 else .75)\n'
            '    arm.set_target("J2", 1.4 if i % 2 else 1.6)\n'
            '    arm.wait(max(0, i+1-arm.state()["time"]-.001))\n')
        for name, text in programs.items():
            self.script(name).write_text(text, encoding="utf8")
        QTest.qWait(150)

    def script(self, name):
        return self.project.root/"scripts"/(name+".py")

    def switch(self):
        for mode in ("observe", "control", "program"):
            self.host.workspace.select(mode)
            self.switches += 1
            W.QApplication.processEvents()
        self.host.workspace.reveal_code()
        assert self.host.workspace.embedded(self.editor) and self.editor.isVisible()

    def key(self, key, modifier=C.Qt.NoModifier):
        self.editor.window().activateWindow()
        self.editor.code.setFocus()
        await_condition(self.editor.code.hasFocus, "编辑器未获焦点", 3)
        QTest.qWait(18)
        QTest.keyClick(self.editor.code, key, modifier)

    def start(self, name, breaks=()):
        assert not self.runner.active and self.worker is None
        self.editor.open_path(self.script(name))
        self.editor.set_breakpoints(list(breaks))
        self.key(C.Qt.Key_F5)
        await_condition(lambda: self.runner.active, f"{name} 的 F5 未启动", 5)
        # 持有对应子进程的真实 Windows 句柄，结束后另行核对退出。不会误认复用的 PID。
        self.worker = ct.windll.kernel32.OpenProcess(0x00100000, False, self.runner.process.pid)
        if not self.worker:
            raise ct.WinError()

    def finish(self, expected):
        r = self.runner
        await_condition(lambda: not r.active, "脚本未结束", 15)
        assert ct.windll.kernel32.WaitForSingleObject(self.worker, 1500) == 0, "脚本进程仍存活"
        ct.windll.kernel32.CloseHandle(self.worker)
        self.worker = None
        self.editor.sync_debug()
        self.editor.set_breakpoints([])
        assert r.last_result == expected, (r.last_result, self.host.console.toPlainText()[-1500:])
        assert not any((r.pipe, r.input_pipe, r.record, r.file_job, r.input_request, r.debug_pause, r.debugging))
        assert not self.editor.script_input.isVisible() and not self.host.script_input.isVisible()
        assert not active_children()
        assert r.last_record not in self.paths
        self.paths.add(r.last_record)
        with r.last_record.open(encoding="utf8") as stream:
            assert json.loads(next(stream))["event"] == "start"
            for line in stream:
                pass
            last = json.loads(line)
        assert last["event"] == "end" and last["result"] == expected
        self.outcomes[expected] += 1

    def teaching(self, auto_end):
        self.host._transport("reset")
        self.host.teach_action.trigger()
        assert self.s.teach.active
        self.s.set_target("J1", .6)
        self.s.wait(.04)
        self.s.pause()
        self.s.set_target("J2", 1.55)
        self.s.wait(.08)
        self.s.pause()
        if auto_end:
            self.start("短轨迹")
            self.finish("脚本完成")
        else:
            self.host.teach_action.trigger()
        assert not self.s.teach.active
        path = self.s.teach.last_record
        assert path not in self.paths
        self.paths.add(path)
        summary, = Recording.read(path).summaries()
        assert summary["reproducible"] and summary["changes"] == 2
        self.recordings += 1
        dialog = TeachExportDialog(self.host)
        dialog.show()
        await_condition(lambda: bool(dialog.sections), "示教未读出")
        if not auto_end:
            await_condition(dialog.fit.send.isEnabled, "路点未生成")
            assert dialog.fit.preview.keys[-1] == round(.12/self.s.dt)
        dialog.fit.radius.setValue(80)
        dialog.reject()
        dialog.deleteLater()

    def cycle(self):
        self.teaching(False)
        self.start("报错")
        self.finish("脚本异常")
        assert "预期的试验错误" in self.host.console.toPlainText()
        self.start("等待输入")
        await_condition(lambda: self.runner.input_request is not None, "没有输入请求")
        token = self.runner.input_request[0]
        self.key(C.Qt.Key_F5, C.Qt.ShiftModifier)
        self.finish("已中止脚本")
        self.start("输入与断点", [2])
        await_condition(lambda: self.runner.input_request is not None, "第二个输入请求未出现")
        assert not self.runner.send_input(token, "过期输入")
        self.switch()
        edit = self.editor.script_input.field
        assert edit.isVisible()
        edit.setText("0.58")
        QTest.keyClick(edit, C.Qt.Key_Return)
        self.wait_line(2)
        self.switch()
        self.key(C.Qt.Key_F10)
        self.wait_line(3)
        assert "0.58" in self.runner.debug_pause["locals"]["angle"]
        self.key(C.Qt.Key_F5)
        self.finish("脚本完成")
        assert self.s.joints()["J1"]["target"] == .58
        self.start("中止")
        await_condition(lambda: "进入循环" in self.host.console.toPlainText().split("运行 中止.py")[-1],
                        "未观察到空循环入口")
        self.key(C.Qt.Key_F5, C.Qt.ShiftModifier)
        self.finish("已中止脚本")
        self.teaching(True)
        assert not self.host._render_failed and not self.host.viewport.image.isNull()

    def wait_line(self, line):
        await_condition(lambda: self.runner.debug_pause and self.runner.debug_pause["line"] == line,
                        f"未在 {line} 行暂停")
        self.editor.sync_debug()
        before = self.s.clock
        QTest.qWait(40)
        assert self.s.clock == before

    def continuous(self):
        """仍用 F5 的 worker、日志和指令时钟。只将 GUI 墙钟定时器换成加速步进。"""
        self.host._transport("reset")
        self.host.physics_timer.stop()
        began = monotonic()
        snapshots = []
        try:
            self.start("长仿真")
            step = self.seconds/4
            while self.runner.active:
                self.runner.poll()
                if self.runner.active:
                    if self.runner.until is None:
                        self.runner.pipe.poll(.002)
                    else:
                        self.runner.advance_clock(100)
                W.QApplication.processEvents()
                if len(snapshots) < 4 and self.s.clock+1e-6 >= step*(len(snapshots)+1):
                    snapshots.append(dict(at_s=round(self.s.clock, 4), **resources()))
                    self.switch()
                assert monotonic()-began < max(90, self.seconds), "长仿真超时"
            self.finish("脚本完成")
            assert len(snapshots) == 4 and abs(self.s.clock-self.seconds) < self.s.dt/2
            return dict(seconds=self.seconds, steps=round(self.s.clock/self.s.dt), dt=self.s.dt,
                        wall_s=round(monotonic()-began, 2), jsonl_bytes=self.runner.last_record.stat().st_size,
                        readings=snapshots, pacing="F5 command clock, 100 steps per event-loop iteration")
        finally:
            self.host.physics_timer.start()

    def close(self):
        self.runner.stop()
        if self.worker:
            ct.windll.kernel32.CloseHandle(self.worker)
        self.host.close()


def run(folder, rounds, seconds):
    ct.windll.kernel32.OpenProcess.restype = wt.HANDLE
    ct.windll.kernel32.WaitForSingleObject.argtypes = [wt.HANDLE, wt.DWORD]
    ct.windll.kernel32.CloseHandle.argtypes = [wt.HANDLE]
    project = Project.open(APP/"examples/V2_J1_J2").save_as(folder/"V2 连续试验")
    test = Exercise(project, seconds)
    started = monotonic()
    try:
        cold = resources()
        test.cycle()
        long = test.continuous()
        warm = resources()
        readings = []
        for i in range(rounds):
            test.cycle()
            point = dict(round=i+1, **resources())
            readings.append(point)
            print(point, flush=True)
            assert point["children"] == 0
        assert len(test.paths) == len(list((project.root/"runs").glob("*.jsonl")))
        delta = {name:round(readings[-1][name]-warm[name],2) for name in warm if not name.startswith("peak")}
        return dict(project="V2_J1_J2", platform=W.QApplication.platformName(),
                    warmup_cycles=1, measured_cycles=rounds, elapsed_s=round(monotonic()-started, 2),
                    f5_starts=sum(test.outcomes.values()), outcomes=test.outcomes,
                    child_exit_verified="WaitForSingleObject on every spawned process and active_children after cleanup",
                    recordings_finished=test.recordings, layout_switches=test.switches,
                    long_run=long, before_warmup=cold, after_warmup=warm, cycles=readings, delta=delta)
    finally:
        test.close()


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--rounds", type=int, default=5)
    p.add_argument("--seconds", type=int, default=600)
    p.add_argument("--report", type=Path)
    args = p.parse_args()
    if args.rounds < 1 or args.seconds < 1:
        p.error("循环次数和仿真秒数须为正整数")
    with TemporaryDirectory(prefix="ArmStudio 连续脚本 ") as tmp:
        os.environ["ARMSTUDIO_SETTINGS_DIR"] = str(Path(tmp)/"settings")
        app = W.QApplication([])
        app.setQuitOnLastWindowClosed(False)
        if app.platformName() == "offscreen":
            G.QFontDatabase.addApplicationFont(str(Path(os.environ["WINDIR"])/"Fonts/msyh.ttc"))
        report = run(Path(tmp), args.rounds, args.seconds)
    output = json.dumps(report, ensure_ascii=False, indent=2)
    if args.report:
        args.report.write_text(output+"\n", encoding="utf8")
    print(output)
