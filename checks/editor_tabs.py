"""用两个同名辅助模块检查源码树、多标签编辑、关闭确认与固定入口 F5。"""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from desktop import await_condition
from studio.example_workspace import copy_template
from studio.ui import MainWindow


def prepare(tmp):
    project = copy_template(ROOT / "examples/bench", tmp / "多文件试验")
    paths = [project.root / "scripts" / side / "helper.py" for side in ("左侧", "右侧")]
    for path in paths:
        path.parent.mkdir()
        path.write_text("def angle():\n    x = 0.04\n    return x\n", encoding="utf8")
    entry = "scripts/试车.py"
    (project.root / entry).write_text(
        "from 左侧 import helper as left\nfrom 右侧 import helper as right\n"
        'arm.set_target("shoulder", left.angle())\narm.set_target("elbow", right.angle())\n'
        'print("多文件运行完成")\n', encoding="utf8")
    project.data["scripts"].insert(0, entry)
    project.save()
    return project, entry, paths


def exercise(host, entry, paths):
    root = host.project.root
    manifest = (root / "project.json").read_bytes()
    host.scripts.setCurrentIndex(host.scripts.findData(entry))
    host.script_clock.setChecked(True)
    editor = host.show_tool("editor", floating=True)
    editor.resize(1050, 700)
    editor.project_sources.select(entry)
    tree, tabs, code = editor.file_tree.tree, editor.tabs, editor.code
    assert editor.path == root / entry and tabs.tabsClosable()

    def key(widget, shortcut):
        editor.window().activateWindow()
        widget.setFocus()
        QTest.qWait(25)
        QTest.keyClick(widget, shortcut)
        QTest.qWait(25)

    def tree_item(path):
        it = W.QTreeWidgetItemIterator(tree)
        while item := it.value():
            if item.data(0, C.Qt.ItemDataRole.UserRole) == path.relative_to(root).as_posix():
                return item
            it += 1

    def edit(path, value, line, column):
        assert editor.path == path
        code.setTextCursor(code.document().find("0.04"))
        code.insertPlainText(value)
        editor.set_breakpoints([line])
        cursor = G.QTextCursor(code.document().findBlockByNumber(line - 1))
        cursor.movePosition(G.QTextCursor.MoveOperation.Right, n=column)
        code.setTextCursor(cursor)
        assert code.document().isModified()
        return tabs.currentIndex(), code.document(), code.toPlainText(), cursor.position()

    def verify(path, saved, line):
        index, doc, text, position = saved
        tabs.setCurrentIndex(index)
        QTest.qWait(20)
        assert editor.path == path and editor.code is code and code.document() is doc
        assert code.toPlainText() == text and doc.isModified()
        assert code.textCursor().position() == position and editor.breakpoints() == [line]
        code.undo()
        assert code.toPlainText() == path.read_text("utf8")
        code.redo()
        assert code.toPlainText() == text and editor.breakpoints() == [line]

    left, right = paths
    await_condition(lambda: all(tree_item(p) for p in paths), "源码树未列出两个包的同名辅助模块")
    assert tree_item(root / entry).text(1) == "F5"
    tree.expandAll()
    tree.setCurrentItem(tree_item(left))
    key(tree, C.Qt.Key.Key_Return)
    first = edit(left, "0.23", 2, 5)
    editor.open_path(right, module=True)
    second = edit(right, "-0.14", 3, 8)
    assert first[1] is not second[1]
    count = tabs.count()
    editor.open_path(left, module=True)
    assert tabs.count() == count and editor.path == left
    verify(left, first, 2)
    verify(right, second, 3)
    assert editor.project_breakpoints() == {left: [2], right: [3]}
    with patch.object(W.QMessageBox, "question", return_value=W.QMessageBox.StandardButton.Cancel) as ask:
        tabs.tabCloseRequested.emit(tabs.currentIndex())
        assert ask.called and tabs.count() == count and editor.path == right
        assert code.toPlainText() == second[2] and code.document().isModified()
    assert all("0.04" in path.read_text("utf8") for path in paths)

    # 当前标签是辅助模块。F5 应先保存两份草稿，再从固定入口依次执行它们。
    for path, line in ((left, 2), (right, 3)):
        key(editor.sources.stack.currentWidget(), C.Qt.Key.Key_F5)
        await_condition(lambda: host.runner.debug_pause or not host.runner.active, "未命中模块断点")
        pause = host.runner.debug_pause
        assert pause and Path(pause["file"]) == path and pause["line"] == line, editor.output.toPlainText()
        editor.sync_debug()
    key(editor.sources.stack.currentWidget(), C.Qt.Key.Key_F5)
    await_condition(lambda: not host.runner.active, "固定入口运行未结束")
    assert host.runner.last_result == "脚本完成", host.runner.last_failure
    assert "多文件运行完成" in editor.output.toPlainText()
    joints = host.session.joints()
    assert joints["shoulder"]["target"] == .23 and joints["elbow"]["target"] == -.14
    for path, saved in zip(paths, (first, second)):
        assert path.read_text("utf8") == saved[2] and not saved[1].isModified()
    assert (root / "project.json").read_bytes() == manifest
    assert all(p.relative_to(root).as_posix() not in host.project.data["scripts"] for p in paths)
    tabs.tabCloseRequested.emit(tabs.currentIndex())
    assert tabs.count() == count - 1

    # 连续两次刷新覆盖扫描尚未结束时新建文件的情况。
    editor.file_tree.create("scripts/路径算法", folder=True)
    editor.file_tree.create("scripts/路径算法/选点")
    new = root / "scripts/路径算法/选点.py"
    await_condition(lambda: tree_item(new) is not None, "新建模块未出现在文件树")
    assert editor.path == new and new.read_bytes() == b""
    code.insertPlainText("step_mm = 15\n")
    tabs.setCurrentIndex(tabs.find(root / entry))

    def press(key, mods=C.Qt.KeyboardModifier.ControlModifier):
        editor.activateWindow()
        code.setFocus()
        QTest.qWait(35)
        QTest.keyClick(code, key, mods)
        QTest.qWait(160)

    press(C.Qt.Key.Key_S, C.Qt.KeyboardModifier.ControlModifier | C.Qt.KeyboardModifier.AltModifier)
    assert new.read_text("utf8") == "step_mm = 15\n" and editor.path == root / entry
    assert (root / "project.json").read_bytes() == manifest
    press(C.Qt.Key.Key_B)
    assert not editor.file_tree.isVisible()
    press(C.Qt.Key.Key_B)
    assert editor.file_tree.isVisible()
    press(C.Qt.Key.Key_Tab)
    assert editor.path == left, editor.path
    press(C.Qt.Key.Key_Tab, C.Qt.KeyboardModifier.ControlModifier | C.Qt.KeyboardModifier.ShiftModifier)
    assert editor.path == root / entry, editor.path
    press(C.Qt.Key.Key_N)
    assert editor.path is None
    press(C.Qt.Key.Key_W)
    assert editor.path is not None
    tabs.setCurrentIndex(tabs.find(root / entry))

    # 在浮动窗口放弃多份修改，主窗口再次运行时只能读到磁盘版本。
    before = {p: p.read_bytes() for p in (root / entry, new)}
    code.insertPlainText('raise RuntimeError("已丢弃的入口")\n')
    tabs.setCurrentIndex(tabs.find(new))
    code.insertPlainText("# 已丢弃的修改")
    editor.drafts.flush()
    records = [p.store.path for p in tabs.pages() if p.document.isModified()]
    assert len(records) == 2 and all(p.exists() for p in records)
    assert not editor.close() and editor.isVisible() and editor.has_changes()
    with patch.object(W.QMessageBox, "question", return_value=W.QMessageBox.StandardButton.Discard):
        assert editor.close()
    assert "editor" not in host.workbenches and all(not p.exists() for p in records)
    host._run_selected()
    await_condition(lambda: not host.runner.active, "主窗口运行未结束")
    assert host.runner.last_result == "脚本完成", host.runner.last_failure
    assert all(p.read_bytes() == data for p, data in before.items())


if __name__ == "__main__":
    app = W.QApplication([])
    with TemporaryDirectory() as directory:
        os.environ["ARMSTUDIO_SETTINGS_DIR"] = directory
        project, entry, paths = prepare(Path(directory))
        host = MainWindow(project)
        host.show()
        try:
            with patch.object(W.QMessageBox, "question", return_value=W.QMessageBox.StandardButton.Cancel):
                exercise(host, entry, paths)
            print("源码树、双稿切换与撤销、关闭与丢弃、固定入口 F5 保存和跨文件断点通过")
        finally:
            host._transport("stop")
            with patch.object(W.QMessageBox, "question", return_value=W.QMessageBox.StandardButton.Discard):
                host.close()
