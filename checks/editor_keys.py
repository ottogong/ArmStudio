"""Visible Windows Qt checks for Python source entry, undo, IME and line-number diagnostics."""
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.project import Project
from studio.ui import MainWindow


def run(app,folder):
    p=Project.open(ROOT/"examples/bench").save_as(folder/"bench")
    win=MainWindow(p)
    win.show()
    editor=win.show_tool("editor")
    code=editor.code
    code.setFocus()
    K=C.Qt.Key
    M=C.Qt.KeyboardModifier
    def key(k,mod=M.NoModifier):
        QTest.keyClick(code,k,mod)
    def set_document(source):
        code.setPlainText(source)
        cursor=code.textCursor()
        cursor.movePosition(G.QTextCursor.MoveOperation.End)
        code.setTextCursor(cursor)
    set_document("def collect():  # measurement")
    key(K.Key_Return)
    assert code.toPlainText().endswith("\n    ")
    QTest.keyClicks(code,"if True:")
    key(K.Key_Return)
    assert code.toPlainText().endswith("\n        ")
    QTest.keyClicks(code,"return 1")
    key(K.Key_Return)
    assert code.toPlainText().endswith("return 1\n        ")
    key(K.Key_Z,M.ControlModifier)
    assert code.toPlainText().endswith("return 1")
    set_document("async def fetch(\n    name,\n):")
    key(K.Key_Return)
    assert code.toPlainText().endswith("\n    ")
    for literal in ['value = "if:"','    # if ready:', '    """note\n    if this:']:
        set_document(literal)
        key(K.Key_Return)
        assert code.toPlainText()==literal+"\n"+("    " if literal.startswith("    ") else "")

    # A selection ending at the first column of the next line should not modify that next line.
    initial="first\n  second\nthird"
    set_document(initial)
    key(K.Key_Home,M.ControlModifier)
    key(K.Key_Down,M.ShiftModifier)
    key(K.Key_Down,M.ShiftModifier)
    assert code.textCursor().selectedText()=="first\u2029  second\u2029"
    key(K.Key_Tab)
    indented="    first\n      second\nthird"
    assert code.toPlainText()==indented and code.textCursor().hasSelection()
    key(K.Key_Tab,M.ShiftModifier)
    assert code.toPlainText()==initial
    key(K.Key_Z,M.ControlModifier)
    assert code.toPlainText()==indented
    key(K.Key_Z,M.ControlModifier)
    assert code.toPlainText()==initial
    # Reverse selection preserves its direction after a block edit.
    cursor=code.textCursor()
    cursor.setPosition(len("first\n  second\n"))
    cursor.setPosition(0,G.QTextCursor.MoveMode.KeepAnchor)
    code.setTextCursor(cursor)
    key(K.Key_Tab)
    assert code.textCursor().position()<code.textCursor().anchor() and code.toPlainText()==indented
    set_document("  ")
    key(K.Key_Tab)
    assert code.toPlainText()=="    "
    key(K.Key_Backtab,M.ShiftModifier)
    assert code.toPlainText()==""
    set_document("\tvalue")
    key(K.Key_Backtab,M.ShiftModifier)
    assert code.toPlainText()=="value" and code.textCursor().positionInBlock()==5

    # Send text through Qt's composition/commit channel rather than inserting it with a cursor.
    set_document("")
    preedit=G.QInputMethodEvent("ce",[])
    app.sendEvent(code,preedit)
    assert code.composing and code.toPlainText()==""
    commit=G.QInputMethodEvent()
    commit.setCommitString("测量🧪")
    app.sendEvent(code,commit)
    assert not code.composing and code.toPlainText()=="测量🧪"
    paste="\nif ready:\n  print('ok')"
    isolated = app.platformName() == "offscreen"
    if isolated:
        # 离屏平台的剪贴板仅在进程内。退出前释放，避免 Qt 析构时再销毁 Python 的 MIME 对象。
        clipboard=app.clipboard()
        try:
            clipboard.setText(paste)
            key(K.Key_V,M.ControlModifier)
        finally:
            clipboard.clear()
    else:
        # 原生窗口直接走编辑器的粘贴入口，避免读取、写入或清空用户的系统剪贴板。
        mime=C.QMimeData()
        mime.setText(paste)
        code.insertFromMimeData(mime)
    assert code.toPlainText()=="测量🧪"+paste
    key(K.Key_Z,M.ControlModifier)
    assert code.toPlainText()=="测量🧪"

    data="def inspect():\n    label = '机械臂'\n    raise ValueError(label)\n\ninspect()\n"
    target=p.root/"scripts"/"line_probe.py"
    target.write_text(data,encoding="utf8")
    code.document().setModified(False)
    editor.open_path(target)
    editor.actions["run"].trigger()
    start=monotonic()
    while win.runner.active:
        assert monotonic()-start<12
        QTest.qWait(35)
    assert code.textCursor().blockNumber()==2 and code.extraSelections()
    assert code.gutter.isVisible() and code.viewportMargins().left()>=code.gutter.width()
    assert "第 3 行" in editor.location.text()
    editor.grab().save(str(ROOT/"evidence/editor-keys.png"))
    set_document("\n".join(f"print({i})" for i in range(140)))
    QTest.qWait(80)
    assert code.firstVisibleBlock().blockNumber()>0 and code.gutter.width()>25
    code.document().setModified(False)
    win.close()
    return dict(platform=app.platformName(),block_and_continuation_indent=True,comment_and_string_colons_checked=True,
                multiline_indent_single_undo=True,reversed_selection=True,ime_preedit_commit=True,
                clipboard_undo=True,paste_method="offscreen Ctrl+V" if isolated else "insertFromMimeData",
                system_clipboard_touched=False,legacy_tab_outdent=True,exception_line=3,scrolling_line_numbers=True)


if __name__=="__main__":
    app=W.QApplication([])
    app.setQuitOnLastWindowClosed(False)
    with TemporaryDirectory() as tmp:
        os.environ["ARMSTUDIO_SETTINGS_DIR"]=str(Path(tmp)/"settings")
        if app.platformName()=="offscreen":
            G.QFontDatabase.addApplicationFont(str(Path(os.environ["WINDIR"])/"Fonts/msyh.ttc"))
        report=run(app,Path(tmp))
    data=json.dumps(report,indent=2,ensure_ascii=False)
    (ROOT/"evidence/editor-keys.json").write_text(data+"\n",encoding="utf8")
    print(data)
