"""复核工程脚本双路线 API、F5、终端、运行记录、取消和大结果领取。"""
import argparse
import json
from math import cos, radians, sin
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter
import traceback

HERE = Path(__file__).resolve()
ROOT = HERE.parents[1]
sys.path[:0] = [str(ROOT), str(HERE.parent)]
ENTRY = "scripts/脚本双路线.py"
SCRIPT = '''from hashlib import sha256
import json
from math import radians
from pathlib import Path

mode, count = Path("用例.txt").read_text("utf8").split()
if mode == "receive":
    from studio import scripting, script_cspace
    from time import sleep
    original = scripting.read_rows
    def wait_for_test(receipt):
        with script_cspace.open_rows(receipt[script_cspace.TRANSFER], "rb"):
            Path("正在领取").touch()
            while Path("等待").exists():
                sleep(.01)
        return original(receipt)
    scripting.read_rows = wait_for_test

arm.wait(.016)
before = arm.state()["time"]
start, end = [-35, 80], [55, 80]
if mode == "partial":
    start, end = [-51, 150], [117, 150]
result = arm.compare_paths([radians(v) for v in start], [radians(v) for v in end],
                           samples=int(count), names=["J1", "J2"])
after = arm.state()["time"]
encoded = json.dumps(result, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
collision = result["joint"]["samples"][result["joint"]["first_blocked"]]["contacts"][0]["pair"] if result["joint"]["first_blocked"] is not None else []
print("PATH_RESULT " + json.dumps(dict(count=len(result["cartesian"]["samples"]),
      times=[before,after], bytes=len(encoded), digest=sha256(encoded).hexdigest(),
      contact=collision, cartesian_ok=result["cartesian"]["ok"],
      failure=(result["cartesian"]["failure"] or {}).get("code"))))
'''


def summary(output):
    return json.loads(output.rsplit("PATH_RESULT ", 1)[1].splitlines()[0])


def gui(folder):
    from PySide6 import QtCore as C, QtWidgets as W
    from PySide6.QtTest import QTest
    from studio.project import Project
    from studio.ui import MainWindow
    from studio.workbench_editor_api import ApiReference
    from teach_frame_edit import await_condition as wait

    app = W.QApplication([])
    host = MainWindow(Project.open(folder / "个人工程"))
    host.show()
    host.workspace.select("program")
    editor = host.show_tool("editor")
    editor.open_path(host.project.root / ENTRY)
    host.script_clock.setChecked(True)
    runner, root = host.runner, host.project.root
    beats, receipts, polls, freezes = [], [], [], []
    pulse = C.QTimer(interval=15, timerType=C.Qt.TimerType.PreciseTimer)
    pulse.timeout.connect(lambda: beats.append(perf_counter()))
    pulse.start()
    original_poll = runner.poll
    def timed_poll():
        active = runner.preview_job is not None
        begin = perf_counter()
        original_poll()
        if active:
            polls.append((perf_counter() - begin) * 1000)
        elif runner.preview_job is not None:
            freezes.append((perf_counter() - begin) * 1000)
    runner.poll = timed_poll
    def launch(mode, count):
        (root / "用例.txt").write_text(f"{mode} {count}", "utf8")
        host.session.reset()
        editor.activateWindow()
        editor.code.setFocus()
        wait(editor.code.hasFocus, "编辑器未获得焦点")
        QTest.keyClick(editor.code, C.Qt.Key_F5)
        wait(lambda: runner.active, "F5 未启动")
        send = runner.pipe.send
        def inspect_receipt(message):
            if len(message) == 2 and isinstance(message[1], dict) and "route_counts" in message[1]:
                size = len(json.dumps(message[1]).encode())
                receipts.append(size)
            return send(message)
        runner.pipe.send = inspect_receipt
    def finished(expected="脚本完成"):
        wait(lambda: not runner.active, "运行未结束", 60)
        assert runner.last_result == expected, (runner.last_result, runner.last_failure)
    def abort():
        editor.activateWindow()
        editor.code.setFocus()
        QTest.keyClick(editor.code, C.Qt.Key_F5, C.Qt.ShiftModifier)
        assert not runner.active and runner.last_result == "已中止脚本"
    try:
        # Open the ordinary F1 reference and the ordinary completion popup on this method.
        ref = {}
        def inspect_reference():
            dialog = W.QApplication.activeModalWidget()
            if isinstance(dialog, ApiReference):
                dialog.search.setText("compare_paths")
                ref["matches"] = dialog.list.count()
                ref["example"] = dialog.source.toPlainText()
                dialog.reject()
        editor.activateWindow()
        editor.code.setFocus()
        wait(editor.code.hasFocus, "F1 编辑器未获得焦点")
        C.QTimer.singleShot(100, inspect_reference)
        QTest.keyClick(editor.code, C.Qt.Key_F1)
        assert ref["matches"] == 1 and "arm.compare_paths(" in ref["example"]
        exec(ref["example"], {"arm": host.session})
        caret = editor.code.textCursor()
        caret.setPosition(editor.code.toPlainText().index("result = arm.compare_") + len("result = arm.compare_"))
        editor.code.setTextCursor(caret)
        QTest.keyClick(editor.code, C.Qt.Key_Space, C.Qt.ControlModifier)
        complete = editor.code.api_completion
        assert complete.suggestions.popup().isVisible() and "compare_paths(" in complete.model.item(0).text()
        complete.suggestions.popup().hide()

        launch("full",10000)
        wait(lambda: runner.preview_job is not None, "未进入后台查询")
        beats.clear()
        finished()
        result = summary(host.console.toPlainText())
        gaps = [(b-a)*1000 for a,b in zip(beats,beats[1:])]
        assert len(gaps) > 4 and receipts and max(receipts) < 4096
        observed = dict(f5=result, heartbeat_count=len(gaps),
                        heartbeat_max_ms=round(max(gaps),2), max_poll_ms=round(max(polls),2),
                        freeze_poll_ms=round(max(freezes),2), receipt_bytes=receipts[-1],
                        completion=True, f1_example_executed=True)
        launch("partial",81)
        finished()
        partial = summary(host.console.toPlainText())
        assert partial["failure"] == "joint_limit" and 0 < partial["count"] < 81
        observed["partial_samples"] = partial["count"]
        launch("bad",10001)
        finished("脚本异常")
        assert "10,000" in runner.last_failure["traceback"]
        launch("cancel",10000)
        wait(lambda: runner.preview_job is not None, "取消前未进入后台查询")
        job = runner.preview_job
        assert job.is_alive()
        abort()
        launch("new",17)
        finished()
        assert summary(host.console.toPlainText())["count"] == 17
        wait(lambda: not job.is_alive(), "旧线程未结束")
        assert job.path is None
        launch("stale",10000)
        wait(lambda: runner.preview_job is not None, "现场变化前未开始计算")
        host.session.set_target("J1", .4)
        finished("脚本异常")
        assert "原现场已改变" in runner.last_failure["traceback"]
        for action in ("abort", "reset"):
            marker, gate = root / "正在领取", root / "等待"
            marker.unlink(missing_ok=True)
            gate.touch()
            launch("receive",399)
            wait(marker.exists, "未取得双曲线回执")
            job = runner.preview_job
            path = job.path
            assert job.awaiting_receipt and path.is_file()
            stamp, n = host.session.clock, len(beats)
            wait(lambda: len(beats) > n + 5, "领取阶段界面未响应")
            assert stamp == host.session.clock
            if action == "abort":
                abort()
                gate.unlink()
            else:
                host.session.reset()
                gate.unlink()
                finished("脚本异常")
                assert "原现场已改变" in runner.last_failure["traceback"]
            assert not path.exists()
        launch("new",17)
        finished()
        assert summary(host.console.toPlainText())["count"] == 17
        assert not list((folder / "tmp").glob("armstudio-cspace-*"))
        return dict(**observed, exception_and_restart=True, cancel_and_stale_while_computing=True,
                    cancel_and_reset_while_receiving=True, leftover_files=0)
    finally:
        pulse.stop()
        runner.stop()
        host.close()
        app.processEvents()


def run(folder):
    from portable_gui_launcher import PrivateDesktop
    from studio.example_workspace import copy_template
    from studio.scene import make_object
    project = copy_template(ROOT / "examples/V2_J1_J2", folder / "个人工程")
    post = make_object("arc_post", "obstacle")
    post.update(pos=[.30*cos(radians(10)), -.15+.30*sin(radians(10))+.244, .12], size=[.008,.008,.08])
    project.data["scene"].append(post)
    (project.root / ENTRY).write_text(SCRIPT, "utf8")
    (project.root / "用例.txt").write_text("full 10000", "utf8")
    project.data["scripts"].insert(0, ENTRY)
    project.save()
    (folder / "tmp").mkdir()
    env = dict(os.environ, ARMSTUDIO_SETTINGS_DIR=str(folder / "设置"), TEMP=str(folder / "tmp"),
               TMP=str(folder / "tmp"), PYTHONIOENCODING="utf8")
    modes = {}
    for name, flags in (("direct", []), ("record", ["--record"])):
        cmd = [sys.executable, "-B", "-X", "utf8", str(ROOT/"main.py"), str(project.root/"project.json"),
               "--no-render", "--script", ENTRY, *flags]
        proc = subprocess.run(cmd, cwd=folder, env=env, capture_output=True, encoding="utf8", timeout=120)
        assert proc.returncode == 0, (proc.stdout[-1500:], proc.stderr[-1500:])
        modes[name] = summary(proc.stdout)
        if flags:
            path = Path(proc.stdout.split("RUN_RECORD=",1)[1].splitlines()[0].strip())
            rows = [json.loads(line) for line in path.read_bytes().splitlines()]
            assert rows[-1]["event"] == "end" and rows[-1]["result"] == "脚本完成"
            assert any("PATH_RESULT" in row.get("text", "") for row in rows)
        (project.root / "用例.txt").write_text("bad 10001", "utf8")
        bad = subprocess.run(cmd, cwd=folder, env=env, capture_output=True, encoding="utf8", timeout=30)
        assert bad.returncode != 0 and "10,000" in (bad.stdout + bad.stderr)
        (project.root / "用例.txt").write_text("full 10000", "utf8")
    env.update(QT_QPA_PLATFORM="windows", QT_SCALE_FACTOR="1.5")
    with PrivateDesktop() as desktop:
        desktop.start(Path(sys.executable).with_name("pythonw.exe"),
                      ["-B","-X","utf8",HERE,"--worker",folder], folder, env)
        assert desktop.kernel.WaitForSingleObject(desktop.proc, 120000) == 0, desktop.windows()
        desktop.kernel.CloseHandle(desktop.proc)
        desktop.proc = None
    observed = json.loads((folder / "gui.json").read_bytes())
    assert "error" not in observed, observed
    row = observed["f5"]
    assert modes["record"] == modes["direct"] == row
    assert row["count"] == 10000 and row["times"] == [.016,.016]
    assert row["contact"] == ["arc_post","forearm_rail"] and row["cartesian_ok"]
    return dict(**modes, **observed, cli_errors_nonzero=True,
                ordinary_and_record_no_render=True, native_private_desktop=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--worker", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.worker:
        try:
            result = gui(args.worker)
        except BaseException:
            result = dict(error=traceback.format_exc())
        (args.worker/"gui.json").write_text(json.dumps(result, ensure_ascii=False), "utf8")
    else:
        with TemporaryDirectory(prefix="ArmStudio F5 双路线 ") as tmp:
            output = json.dumps(run(Path(tmp)), ensure_ascii=False, indent=2)
        if args.report:
            args.report.write_text(output+"\n", "utf8")
        print(output)
