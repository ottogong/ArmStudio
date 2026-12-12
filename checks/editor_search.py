"""真实 Qt 键盘查改中文/Unicode 脚本、异常栈与执行时源码，包含未保存稿和磁盘并发变更。"""
import json
import os
from pathlib import Path
import py_compile
import sys
from tempfile import TemporaryDirectory
from time import monotonic

os.environ.setdefault("QT_SCALE_FACTOR", "1.5")
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from studio.project import Project
from studio.ui import MainWindow

K, M = C.Qt.Key, C.Qt.KeyboardModifier


def wait(pred, note):
    limit = monotonic()+15
    while not pred():
        if monotonic() > limit:
            raise AssertionError(note)
        QTest.qWait(20)


def key(widget, which, mod=M.NoModifier):
    QTest.keyClick(widget, which, mod)
    QTest.qWait(15)


def ime(widget, text):
    event = G.QInputMethodEvent()
    event.setCommitString(text)
    W.QApplication.sendEvent(widget, event)


def field(widget, text):
    key(widget, K.Key_A, M.ControlModifier)
    ime(widget, text)


def check(tmp):
    project = Project.open(ROOT/"examples/bench").save_as(tmp/"查改 实验")
    host = MainWindow(project)
    host.show()
    editor = host.show_tool("editor")
    editor.resize(475, 445)
    entry = project.root/"scripts/入口.py"
    helper = project.root/"scripts/动作工具.py"
    helper_src = 'import json\n\ndef 读取():\n    return json.loads("坏消息")\n'
    entry_src = ('from pathlib import Path\nfrom time import sleep\nfrom 动作工具 import 读取\n'
                 'print("进入等待")\nwhile not Path("go").exists():\n    sleep(0.01)\n读取()\n')
    entry.write_text(entry_src, encoding="utf8")
    helper.write_text(helper_src, encoding="utf8")
    py_compile.compile(str(helper), doraise=True)
    editor.open_path(entry)
    editor.activateWindow()
    editor.code.setFocus()
    QTest.qWait(65)
    original = '# 🟥红方块\n目标 = "红方块"\nprint("红方块")\n'
    editor.code.setPlainText(original)
    editor.set_breakpoints([3])
    key(editor.code, K.Key_F, M.ControlModifier)
    bar = editor.search
    assert bar.isVisible() and W.QApplication.focusWidget() is bar.query
    field(bar.query, "红方块")
    assert editor.code.textCursor().blockNumber() == 0 and editor.code.textCursor().selectedText() == "红方块"
    key(bar.query, K.Key_Return)
    assert editor.code.textCursor().blockNumber() == 1
    key(bar.query, K.Key_F3, M.ShiftModifier)
    assert editor.code.textCursor().blockNumber() == 0
    key(bar.query, K.Key_F3, M.ShiftModifier)
    assert editor.code.textCursor().blockNumber() == 2
    field(bar.query, "不在文件中")
    assert "未找到" in editor.statusBar().currentMessage()
    key(bar.query, K.Key_H, M.ControlModifier)
    field(bar.query, "红方块")
    key(bar.query, K.Key_Tab)
    assert W.QApplication.focusWidget() is bar.replacement, W.QApplication.focusWidget()
    field(bar.replacement, "绿方块")
    key(bar.replacement, K.Key_Return, M.ControlModifier)
    assert editor.code.toPlainText() == original.replace("红方块", "绿方块") and editor.breakpoints() == [3]
    assert "3 处" in editor.statusBar().currentMessage()
    assert editor.grab().save(str(ROOT/"evidence/editor-search.png"))
    key(bar.replacement, K.Key_Escape)
    key(editor.code, K.Key_Z, M.ControlModifier)
    assert editor.code.toPlainText() == original and editor.breakpoints() == [3]
    key(editor.code, K.Key_H, M.ControlModifier)
    field(bar.query, "红方块")
    key(bar.query, K.Key_Tab)
    field(bar.replacement, "红方块_R")
    key(bar.replacement, K.Key_Return)
    assert editor.code.toPlainText().count("_R") == 1
    key(bar.replacement, K.Key_Escape)

    def line_input():
        dialog = W.QApplication.activeModalWidget()
        if not isinstance(dialog, W.QInputDialog):
            C.QTimer.singleShot(10, line_input)
            return
        spin = dialog.findChild(W.QSpinBox)
        key(spin, K.Key_A, M.ControlModifier)
        QTest.keyClicks(spin, "2")
        key(spin, K.Key_Return)

    C.QTimer.singleShot(10, line_input)
    key(editor.code, K.Key_G, M.ControlModifier)
    assert editor.code.textCursor().blockNumber() == 1
    # F5 saves the normal editable entry. The helper will call into stdlib JSON frames.
    editor.code.setPlainText(entry_src)
    editor.set_breakpoints([])
    key(editor.code, K.Key_F5)
    wait(lambda: host.runner.active and "进入等待" in editor.output.toPlainText(), "F5 尚未进入辅助模块")
    helper.write_text("# 磁盘上的新版本\n"+helper_src, encoding="utf8")
    key(editor.code, K.Key_End, M.ControlModifier)
    ime(editor.code, "# 手写草稿")
    assert editor.code.document().isModified()
    (project.root/"go").touch()
    wait(lambda: not host.runner.active and editor.errors.isVisible(), "F5 的异常没有返回")
    assert editor.sources.stack.currentWidget() is editor.code and editor.code.toPlainText().endswith("# 手写草稿")
    failure = host.runner.last_failure
    frames = [(Path(f["file"]).name, f["line"]) for f in failure["frames"]]
    assert frames == [("动作工具.py", 4), ("入口.py", 7)], frames
    assert "JSONDecodeError" in failure["traceback"] and "decoder.py" in failure["traceback"]
    assert failure["sources"][str(helper)]["text"].splitlines() == helper_src.splitlines()
    key(editor.code, K.Key_F4)
    readonly = editor.sources.helper
    assert readonly.isReadOnly() and readonly.toPlainText() == helper_src and readonly.textCursor().blockNumber() == 3
    key(readonly, K.Key_F9)
    assert not editor.project_breakpoints() and not editor.actions["save"].isEnabled()
    key(readonly, K.Key_H, M.ControlModifier)
    assert bar.isVisible() and not bar.replace_row.isVisible()
    field(bar.query, "坏消息")
    assert readonly.textCursor().selectedText() == "坏消息"
    key(bar.query, K.Key_Escape)
    assert editor.grab().save(str(ROOT/"evidence/editor-exception.png"))
    key(readonly, K.Key_F4)
    assert readonly.toPlainText() == entry_src and editor.sources.stack.currentWidget() is readonly
    assert "# 手写草稿" not in readonly.toPlainText() and editor.code.toPlainText().endswith("# 手写草稿")
    key(readonly, K.Key_F4)
    # Edit disk source explicitly. A cancelled unsaved prompt must keep both the snapshot and unsaved entry.
    def cancel():
        box = W.QApplication.activeModalWidget()
        if not isinstance(box, W.QMessageBox):
            C.QTimer.singleShot(10, cancel)
            return
        key(box, K.Key_Escape)
    C.QTimer.singleShot(10, cancel)
    key(editor.errors.edit_btn, K.Key_Space)
    assert editor.path == entry and editor.code.document().isModified() and readonly.toPlainText() == helper_src
    editor.errors.dismiss()
    key(editor.code, K.Key_Z, M.ControlModifier)
    assert editor.code.toPlainText() == entry_src
    # SyntaxError occurs before the imported file has an execution frame.
    broken = project.root/"scripts/语法坏例.py"
    broken.write_text("def broken(:\n    pass\n", encoding="utf8")
    editor.code.setPlainText("import 语法坏例\n")
    key(editor.code, K.Key_F5)
    wait(lambda: not host.runner.active and editor.errors.isVisible(), "SyntaxError 没有定位")
    assert editor.sources.helper_path == broken and editor.sources.helper.textCursor().blockNumber() == 0
    assert "SyntaxError" in editor.output.toPlainText()
    editor.errors.edit_source()
    assert editor.path == broken and not editor.code.isReadOnly() and editor.sources.stack.currentWidget() is editor.code
    # Run through the host with the editor closed. Reopening must expose the last genuine exception.
    scale=editor.devicePixelRatioF()
    assert host._close_tools()
    host.run_script(entry)
    wait(lambda: not host.runner.active and host.runner.last_failure, "关闭编辑器时的 F5 异常丢失")
    host.resize(540,470)
    host.workspace.select("program")
    reopened=host.workbenches["editor"]
    assert host.workspace.embedded(reopened) and reopened.errors.isVisible() and "SyntaxError" in reopened.output.toPlainText()
    source=reopened.sources.stack.currentWidget()
    # 关闭独立窗口后 Qt 会异步激活主窗口。等真实焦点落在嵌入源码上再发送一次快捷键。
    wait(lambda: host.isActiveWindow() and source.hasFocus(), "嵌入的异常源码没有获得键盘焦点")
    key(source,K.Key_F,M.ControlModifier)
    assert reopened.search.isVisible() and W.QApplication.focusWidget() is reopened.search.query
    field(reopened.search.query,"broken")
    assert source.textCursor().selectedText()=="broken"
    key(reopened.search.query,K.Key_Escape)
    # CPython's timestamp cache accepts an equal-size source with the same timestamp.
    # A differing code object cannot be presented as the source actually executed.
    cached=project.root/"scripts/旧缓存.py"
    replaced='def f():\n    raise RuntimeError("old issue")\n'
    cached.write_text(replaced, encoding="utf8")
    before=cached.stat()
    py_compile.compile(str(cached),doraise=True,invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP)
    cached.write_text(replaced.replace("old","new"),encoding="utf8")
    os.utime(cached,ns=(before.st_atime_ns,before.st_mtime_ns))
    stale_entry=project.root/"scripts/cache_entry.py"
    stale_entry.write_text("from 旧缓存 import f\nf()\n",encoding="utf8")
    host.run_script(stale_entry)
    wait(lambda: not host.runner.active and host.runner.last_failure,"缓存错配用例没有返回")
    assert "RuntimeError: old issue" in host.runner.last_failure["traceback"]
    assert Path(host.runner.last_failure["frames"][0]["file"])==cached
    assert str(cached) not in host.runner.last_failure["sources"]
    assert reopened.sources.helper_path is None and "无法核对" in reopened.sources.helper.toPlainText()
    assert host.close()
    return dict(scale_factor=scale, editor_logical_width=475,
                literal_unicode_query="红方块", matched_lines=[1,2,3], bulk_undo_steps=1,
                breakpoint_after_undo=3, goto_line=2, search_in_readonly=True, replace_in_readonly=False,
                dirty_entry_and_undo_preserved=True, changed_helper_used_runtime_source=True,
                runtime_project_frames=frames, external_frames_in_traceback_only=True,
                syntax_error=["语法坏例.py",1], explicit_open_disk=True, embedded_search=True,
                reopened_after_failure=True, historical_source_f9_protected=True,
                mismatched_pyc_source_withheld=True)


if __name__ == "__main__":
    app = W.QApplication([])
    app.setQuitOnLastWindowClosed(False)
    with TemporaryDirectory() as folder:
        os.environ["ARMSTUDIO_SETTINGS_DIR"] = str(Path(folder)/"settings")
        if app.platformName()=="offscreen":
            G.QFontDatabase.addApplicationFont(str(Path(os.environ["WINDIR"])/"Fonts/msyh.ttc"))
        result = check(Path(folder))
    (ROOT/"evidence/editor-search.json").write_text(json.dumps(result, ensure_ascii=False, indent=2)+"\n", "utf8")
    print(json.dumps(result, ensure_ascii=True, indent=2))
