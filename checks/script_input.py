"""桌面 F5、主窗口与后台参数扫描的真实 Python 标准输入。"""
from math import radians
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from desktop import await_condition
from studio.parameter_sweep import read_experiment, run_sweep
from studio.project import Project
from studio.ui import MainWindow


PROGRAM = '''import json, math, sys
from pathlib import Path
angle = float(input("请输入角度："))
label = input("请输入中文名称：")
empty = sys.stdin.readline()
head = sys.stdin.readline(2)
tail = sys.stdin.readline()
eof = sys.stdin.readline()
try:
    input("已结束输入")
except EOFError:
    sticky = True
arm.set_target("shoulder", math.radians(angle))
arm.wait(.5)
feedback = arm.joints()["shoulder"]["value"]
Path("结果.json").write_text(json.dumps([angle,label,empty,head,tail,eof,sticky,feedback]), encoding="utf8")
print("已执行", label, feedback)
'''


def exercise(root):
    project = Project.open(ROOT/"examples/bench").save_as(root/"个人 工程")
    script = project.root/"scripts/输入与驱动.py"
    script.write_text(PROGRAM, encoding="utf8")
    host = MainWindow(project)
    host.show()
    editor = host.show_tool("editor")
    runner = host.runner

    def wait_request(bar):
        await_condition(lambda: runner.input_request and bar.isVisible(), "未显示标准输入行")
        return runner.input_request

    def send(bar, value):
        wait_request(bar)
        # 经 Qt 输入法提交文字，覆盖中文；回车还可发送真正的空行。
        event = G.QInputMethodEvent()
        event.setCommitString(value)
        W.QApplication.sendEvent(bar.field, event)
        assert bar.field.text() == value
        QTest.keyClick(bar.field, C.Qt.Key.Key_Return)

    def start_f5():
        editor.window().activateWindow()
        editor.code.setFocus()
        QTest.qWait(100)
        QTest.keyClick(editor.code, C.Qt.Key.Key_F5)
        await_condition(lambda: runner.active, "F5 未启动脚本")

    def finished():
        await_condition(lambda: not runner.active, "脚本未退出")
        assert not host.script_input.isVisible() and not editor.script_input.isVisible()
        return json.loads(runner.last_record.read_text("utf8").splitlines()[-1])["result"]

    try:
        assert not host.workspace.embedded(editor)
        editor.open_path(script)
        host.script_clock.setChecked(True)
        start_f5()
        bar = editor.script_input
        token, prompt = wait_request(bar)
        assert prompt == "请输入角度：" and bar.field.hasFocus()
        before = host.session.clock
        QTest.qWait(140)
        assert host.session.clock == before
        send(bar, "20")
        assert wait_request(bar)[1] == "请输入中文名称："
        assert not runner.send_input(token, "过期的输入")
        send(bar, "右侧夹爪")
        assert wait_request(bar)[1] == ""
        send(bar, "")
        send(bar, "夹爪甲乙")
        wait_request(bar)
        QTest.mouseClick(bar.eof, C.Qt.MouseButton.LeftButton)
        status = finished()
        assert status == "脚本完成", (status, editor.output.toPlainText())
        result = json.loads((project.root/"结果.json").read_text("utf8"))
        assert result[:7] == [20,"右侧夹爪","\n","夹爪","甲乙\n","",True], result
        assert abs(result[7]-radians(20)) < .025, result
        assert abs(host.session.joints()["shoulder"]["target"]-radians(20)) < 1e-12
        assert "已执行 右侧夹爪" in editor.output.toPlainText()

        embedded = script.with_name("嵌入调试.py")
        embedded.write_text('answer = input("断点后输入：")\nprint("调试结果", answer)\n', encoding="utf8")
        host.workspace.select("program")
        host.workspace.reveal_code()
        assert host.workspace.embedded(editor)
        editor.open_path(embedded)
        editor.set_breakpoints([1,2])
        host.display_timer.stop()
        start_f5()
        await_condition(lambda: runner.debug_pause, "未到输入前断点")
        assert runner.debug_pause["line"] == 1 and not runner.input_request
        assert editor.actions["next"].isEnabled() and editor.actions["run"].isEnabled()
        QTest.keyClick(editor.code,C.Qt.Key.Key_F5)
        send(bar, "嵌入窗口")
        await_condition(lambda: runner.debug_pause, "未到输入后断点")
        assert runner.debug_pause["line"] == 2 and "嵌入窗口" in runner.debug_pause["locals"]["answer"]
        QTest.keyClick(editor.code,C.Qt.Key.Key_F5)
        assert finished() == "脚本完成"
        assert not editor.code.isReadOnly() and not editor.actions["next"].isEnabled()
        host.display_timer.start()

        editor.set_breakpoints([])
        start_f5()
        wait_request(bar)
        QTest.keyClick(bar.field, C.Qt.Key.Key_F5, C.Qt.KeyboardModifier.ShiftModifier)
        assert finished() == "已中止脚本"

        host.workspace.select("control")
        host.script_clock.setChecked(False)
        direct = script.with_name("主台输入.py")
        direct.write_text('import sys\nvalue = sys.stdin.readline().strip()\nprint("主台结果",value)\n', encoding="utf8")
        host.add_script(direct)
        host.activateWindow()
        QTest.qWait(80)
        host.run_btn.click()
        wait_request(host.script_input)
        before = host.session.clock
        await_condition(lambda: host.session.clock > before+.04, "实时仿真在等待输入时停滞")
        delta = host.session.clock-before
        # The worker and its input use the simulation timer. Freeze just the slower viewport
        # timer so a draw cannot mask an out-of-date QAction between finish and the next click.
        host.display_timer.stop()
        send(host.script_input, "主台中文")
        assert finished() == "脚本完成" and "主台结果 主台中文" in host.console.toPlainText()
        def available():
            return dict(runner_active=runner.active, run=host.run_btn.isEnabled(),
                        abort=host.abort_btn.isEnabled(), display_timer=host.display_timer.isActive())
        ready=available()
        assert ready==dict(runner_active=False,run=True,abort=False,display_timer=False),ready
        host.run_btn.click()
        wait_request(host.script_input)
        QTest.mouseClick(host.abort_btn, C.Qt.MouseButton.LeftButton)
        aborted = finished()
        assert "中止" in aborted or "停止" in aborted, aborted
        assert available()==ready
        host.run_btn.click()
        wait_request(host.script_input)
        host._transport("pause")
        clock=host.session.clock
        QTest.qWait(90)
        assert runner.active and host.session.clock==clock
        assert not host.run_btn.isEnabled() and host.abort_btn.isEnabled()
        QTest.mouseClick(host.script_input.eof,C.Qt.MouseButton.LeftButton)
        host._transport("start")
        assert finished()=="脚本完成" and available()==ready
        # Reopen the input a fourth time immediately after EOF completion.
        host.run_btn.click()
        wait_request(host.script_input)
        host.abort_btn.click()
        assert finished()=="已中止脚本" and available()==ready
    finally:
        runner.stop()
        host.close()
    cli = subprocess.run([sys.executable, "-X", "utf8", str(ROOT/"main.py"), str(project.root),
                          "--script", "scripts/"+script.name], input="25\n终端\n\n夹爪甲乙\n",
                         capture_output=True, encoding="utf8", timeout=30)
    assert cli.returncode == 0 and "已执行 终端" in cli.stdout, (cli.stderr, cli.stdout)
    experiment = read_experiment(run_sweep(project, "scripts/"+direct.name, "kp:shoulder", [18,4], "shoulder"))
    assert experiment["status"] == "completed_with_errors"
    assert all(t["status"] == "failed" and "后台运行没有标准输入界面" in t["reason"] for t in experiment["trials"])
    return dict(separate_editor_f5=result,embedded_debug_lines=[1,2],main_window_line="主台中文",
                editor_shift_f5=True, native_console_unchanged=True,
                aborted=aborted, realtime_advance_while_waiting_s=delta, command_clock_advance_while_waiting_s=0,
                immediate_rerun=ready,paused_eof_resume=True,rerun_after_abort=True,
                background_results=[t["reason"] for t in experiment["trials"]])


def private_desktop(folder):
    import ctypes as ct
    from ctypes import wintypes as wt
    from portable_gui_launcher import PrivateDesktop
    dest=folder/"result.json"
    env=dict(os.environ,QT_QPA_PLATFORM="windows",ARMSTUDIO_SETTINGS_DIR=str(folder/"设置"))
    with PrivateDesktop() as desk:
        desk.start(sys.executable,["-B","-X","utf8",Path(__file__).resolve(),"--report",dest,
                                   "--error-file",folder/"error.txt"],folder,env)
        assert desk.kernel.WaitForSingleObject(desk.proc,90000)==0,"原生标准输入回归超时"
        code=wt.DWORD()
        desk.kernel.GetExitCodeProcess(desk.proc,ct.byref(code))
        desk.kernel.CloseHandle(desk.proc)
        desk.proc=None
        error=folder/"error.txt"
        assert code.value==0,error.read_text("utf8") if error.is_file() else code.value
        return json.loads(dest.read_text("utf8"))


if __name__ == "__main__":
    import argparse
    import traceback
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--private",action="store_true",help="在 Windows 私有桌面运行")
    parser.add_argument("--report",type=Path,default=ROOT/"evidence/script-input.json")
    parser.add_argument("--error-file",type=Path,help=argparse.SUPPRESS)
    args=parser.parse_args()
    with TemporaryDirectory(prefix="ArmStudio 标准输入 ") as folder:
        work=Path(folder)
        if args.private:
            report=private_desktop(work)
        else:
            os.environ["ARMSTUDIO_SETTINGS_DIR"]=str(work/"设置")
            app=W.QApplication([])
            try:
                report=exercise(work)
                report["qt_platform"]=app.platformName()
            except BaseException:
                if args.error_file:
                    args.error_file.write_text(traceback.format_exc(),"utf8")
                raise
    out=json.dumps(report,ensure_ascii=False,indent=2)
    args.report.write_text(out+"\n",encoding="utf8")
    print(out)
