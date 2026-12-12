"""在桌面编辑器按真实快捷键，验证断点、物理时钟、相机预览和中止。"""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from desktop import await_condition
from studio.project import Project
from studio.ui import MainWindow


SOURCE = '''import cv2 as cv

def area(mask):
    pixels = cv.countNonZero(mask)
    return pixels

arm.reset()
arm.set_target("elbow", -0.28)
arm.wait(0.75)
frame = arm.capture("overhead", depth=True)
bgr = frame["bgr"]
angle = arm.joints()["elbow"]["value"]
gray = cv.cvtColor(bgr, cv.COLOR_BGR2GRAY)
count = area(gray)
print("已测量", count, angle)
'''


def exercise(folder):
    project = Project.open(ROOT/"examples/bench").save_as(folder/"debug")
    script = project.root/"scripts"/"inspect_camera.py"
    script.write_text(SOURCE, encoding="utf8")
    window = MainWindow(project)
    window.show()
    editor = window.show_tool("editor")
    editor.open_path(script)
    editor.activateWindow()
    editor.code.setFocus()
    QTest.qWait(150)

    def key(k, mods=C.Qt.KeyboardModifier.NoModifier):
        QTest.keyClick(editor.code, k, mods)

    def select(line):
        block = editor.code.document().findBlockByNumber(line-1)
        editor.code.setTextCursor(G.QTextCursor(block))

    def paused(line):
        await_condition(lambda: editor.code.paused_line == line, f"没有停在第 {line} 行")
        current = window.runner.debug_pause
        assert current["line"] == line and Path(current["file"]) == script
        return current

    K = C.Qt.Key
    select(6)
    key(K.Key_F9)
    assert editor.breakpoints() == []
    select(13)
    key(K.Key_F9)
    assert editor.breakpoints() == [13]
    # Change lines above a breakpoint, and undo without losing its location.
    select(1)
    editor.code.insertPlainText("# 临时备注\n")
    assert editor.breakpoints() == [14]
    editor.code.undo()
    assert editor.breakpoints() == [13]
    key(K.Key_F5)
    hit = paused(13)
    assert abs(float(hit["locals"]["angle"])+.28) < .001
    assert "ndarray" in hit["locals"]["bgr"] and hit["preview"]["kind"] == "bgr"
    assert editor.preview.canvas.original is not None and editor.code.isReadOnly()
    stamp = window.session.clock
    for name in ("start", "step"):
        window.findChild(G.QAction, "action_"+name).trigger()
    QTest.qWait(250)
    assert window.session.clock == stamp and window.runner.debug_pause is hit
    editor.resize(980,700)
    QTest.qWait(100)
    assert editor.grab().save(str(ROOT/"evidence/debug-breakpoint.png"))
    key(K.Key_F10)
    gray = paused(14)
    assert gray["preview"]["source"] == "gray" and gray["preview"]["kind"] == "gray"
    key(K.Key_F10)
    end = paused(15)
    assert int(end["locals"]["count"]) > 0 and end["function"] == "<module>"
    key(K.Key_F5)
    await_condition(lambda: not window.runner.active and not editor.code.isReadOnly(), "调试未退出")
    assert '已测量' in editor.output.toPlainText()
    rows = [json.loads(s) for s in window.runner.last_record.read_text(encoding="utf8").splitlines()]
    stops = [r for r in rows if r["event"] == "debug_pause"]
    assert [r["line"] for r in stops] == [13,14,15]
    assert all("locals" not in r and "preview" not in r for r in stops)
    key(K.Key_F5)
    paused(13)
    key(K.Key_F5, C.Qt.KeyboardModifier.ShiftModifier)
    await_condition(lambda: not window.runner.active and not editor.code.isReadOnly(), "断点中止失败")
    assert window.runner.debug_pause is None and not window.runner.debugging
    editor.set_breakpoints([])
    key(K.Key_F5)
    await_condition(lambda: not window.runner.active, "普通 F5 运行失败")
    assert editor.output.toPlainText().rstrip().endswith("脚本完成")
    window.close()
    return {"verified_pause_lines":[r["line"] for r in stops],"elbow_rad":float(hit["locals"]["angle"]),
            "frozen_clock_s":stamp,"bgr_source_resolution":[hit["preview"]["original_width"],hit["preview"]["original_height"]],
            "gray_pixels":int(end["locals"]["count"]),"abort_and_restart":True,"pause_logs_exclude_locals":True}


if __name__ == "__main__":
    app = W.QApplication([])
    app.setQuitOnLastWindowClosed(False)
    with TemporaryDirectory() as tmp:
        result = exercise(Path(tmp))
    report = json.dumps(result, ensure_ascii=False, indent=2)
    (ROOT/"evidence/debug-breakpoint.json").write_text(report+"\n", encoding="utf8")
    print(report)
