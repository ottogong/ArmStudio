"""真实 Windows Qt 按键、面板、进程和隐藏文档；测试工程均为临时副本。"""
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic

os.environ.setdefault("QT_SCALE_FACTOR","1.5")
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.project import Project
from studio.ui import MainWindow


def wait(predicate, message):
    limit = monotonic()+15
    while not predicate():
        if monotonic()>limit:
            raise AssertionError(message)
        QTest.qWait(15)


def check(folder):
    p = Project.open(ROOT/"examples/bench").save_as(folder/"first")
    second = p.save_as(folder/"second")
    host = MainWindow(p)
    host.resize(1060,640)
    host.show()
    host.activateWindow()
    layout = host.workspace
    K, M = C.Qt.Key, C.Qt.KeyboardModifier
    key = QTest.keyClick
    def click_mode(name):
        host.activateWindow()
        QTest.qWait(35)
        QTest.mouseClick(host.findChild(W.QToolButton,"layout_"+name),C.Qt.MouseButton.LeftButton)
        wait(lambda:layout.mode==name,name)
    def find(query):
        QTest.qWait(35)
        active = W.QApplication.focusWidget() or host
        key(active,K.Key_K,M.ControlModifier)
        wait(lambda:layout.finder is not None and layout.finder.isVisible(),"Ctrl+K 未打开")
        finder = layout.finder
        finder.query.setText(query)
        return finder
    def command(query, expected):
        finder = find(query)
        item = finder.results.currentItem()
        assert item,query
        act = item.data(0,C.Qt.ItemDataRole.UserRole)
        assert act.objectName()==expected,(query,act.objectName())
        seen = []
        def triggered(*_): seen.append(True)
        act.triggered.connect(triggered)
        key(finder.query,K.Key_Return)
        wait(lambda:layout.finder is None,"命令未关闭")
        assert seen==[True], (expected,seen)
        act.triggered.disconnect(triggered)
    def capture(suffix,widget=host):
        QTest.qWait(100)
        assert not host._render_failed and widget.grab().save(str(ROOT/f"evidence/workspace-{suffix}.png"))
    wait(lambda:not host.viewport.image.isNull(),"初始视图")
    assert host.tree.isVisible() and host.send_btn.isVisible()
    session = host.session
    original_editor = host.show_tool("editor")
    assert original_editor.isWindow()
    original_editor.code.appendPlainText("# detached edit")
    original_editor.code.setFocus()
    command("programming","action_workspace_program")
    editor = host.workbenches["editor"]
    assert editor is original_editor and editor.isVisible() and not editor.isWindow() and host.viewport.isVisible()
    assert editor.code.document().isModified() and editor.code.toPlainText().endswith("# detached edit")
    original = editor.code.toPlainText()
    editor.code.moveCursor(G.QTextCursor.MoveOperation.End)
    editor.code.insertPlainText("\n# preserved-edit")
    edited = editor.code.toPlainText()
    cursor = editor.code.textCursor().position()
    position = editor.path
    editor.set_breakpoints([3])
    click_mode("control")
    command("观察","action_workspace_observe")
    assert host.viewport.isVisible() and not host.tree.isVisible() and not host.console.isVisible()
    wait(lambda:"接触" in layout.live.text(),"观察接触反馈")
    capture("observe")
    assert host.session is session and host.session.status=="paused"
    click_mode("program")
    assert host.workbenches["editor"] is editor and editor.path==position and editor.code.toPlainText()==edited
    assert editor.breakpoints()==[3] and editor.code.textCursor().position()==cursor
    key(editor.code,K.Key_Z,M.ControlModifier)
    assert editor.code.toPlainText()==original
    editor.code.insertPlainText("\n# workspace-saved")
    key(editor.code,K.Key_S,M.ControlModifier)
    assert "# workspace-saved" in position.read_text(encoding="utf8") and not editor.code.document().isModified()
    capture("program")
    key(editor.code,K.Key_F5)
    wait(lambda:host.runner.debug_pause is not None,"F5 断点")
    pause = host.runner.debug_pause
    runner = host.runner
    pid = runner.process.pid
    stamp = session.clock
    click_mode("observe")
    QTest.qWait(100)
    assert host.runner is runner and runner.process.pid==pid and session.clock==stamp
    click_mode("program")
    assert editor.code.paused_line==pause["line"] and editor.code.isReadOnly()
    host.activateWindow()
    editor.code.setFocus()
    QTest.qWait(40)
    key(editor.code,K.Key_F5)
    wait(lambda:host.session.clock>stamp+.12,"继续运行")
    click_mode("control")
    moving = host.session.clock
    click_mode("observe")
    wait(lambda:host.session.clock>moving+.03,"切换布局后仿真未推进")
    wait(lambda:not host.runner.active,"脚本未完成")
    click_mode("program")
    assert "脚本完成" in editor.output.toPlainText() and not editor.code.isReadOnly()
    click_mode("control")
    host.goal.setValue(-8)
    command("joint target","action_send_goal")
    assert abs(session.joints()[host.joint_select.currentText()]["target"]+8*3.141592653589793/180)<1e-6
    finder = find("RGB-D")
    assert finder.results.currentItem().data(0,C.Qt.ItemDataRole.UserRole).objectName()=="action_instruments"
    capture("command",finder)
    finder.query.setText("不存在的命令x123")
    key(finder.query,K.Key_Return)
    assert finder.isVisible() and finder.results.topLevelItemCount()==0
    key(finder.query,K.Key_Escape)
    finder = find("中止脚本")
    assert finder.results.topLevelItemCount()==0
    key(finder.query,K.Key_Escape)
    finder = find("")
    key(finder.query,K.Key_Down)
    assert finder.results.indexOfTopLevelItem(finder.results.currentItem())==1
    key(finder.query,K.Key_Up)
    key(finder.query,K.Key_Escape)
    command("RGB-D","action_instruments")
    assert "instruments" in host.workbenches,host.console.toPlainText()[-1600:]
    instruments = host.workbenches["instruments"]
    assert instruments.isVisible()
    instruments.close()
    host.activateWindow()
    QTest.qWait(80)
    sizes = []
    for width,height in ((808,492),(495,398)):
        host.resize(width,height)
        QTest.qWait(80)
        assert layout.compact and host.size()==C.QSize(width,height),(host.size(),width,height)
        for page,widget in (("view",host.viewport),("right",host.goal),("tree",host.tree),("log",host.console)):
            layout.pages.setCurrentIndex(layout.pages.findData(page))
            QTest.qWait(25)
            assert widget.isVisible()
            center = widget.mapTo(host,widget.rect().center())
            assert host.rect().contains(center), (page,center)
        click_mode("program")
        assert editor.isVisible()
        layout.pages.setCurrentIndex(layout.pages.findData("view"))
        assert host.viewport.isVisible() and not editor.isVisible()
        layout.pages.setCurrentIndex(layout.pages.findData("code"))
        assert editor.isVisible() and editor.path==position
        if width==495:
            capture("compact")
        sizes.append([host.width(),host.height(),host.devicePixelRatioF()])
        click_mode("control")
    click_mode("program")
    editor.code.appendPlainText("# hidden dirty source")
    click_mode("observe")
    def cancel():
        dialog = W.QApplication.activeModalWidget()
        if isinstance(dialog,W.QMessageBox):
            dialog.button(W.QMessageBox.StandardButton.Cancel).click()
        else:
            C.QTimer.singleShot(10,cancel)
    C.QTimer.singleShot(10,cancel)
    host.open_project(second.root/"project.json")
    assert host.project.root==p.root and host.session is session and editor.code.document().isModified()
    click_mode("program")
    key(editor.code,K.Key_S,M.ControlModifier)
    host.open_project(second.root/"project.json")
    fresh = host.workbenches["editor"]
    assert fresh is not editor and fresh.path.is_relative_to(second.root) and fresh.isVisible()
    assert host.close()
    return dict(pixel_sizes_logical=sizes, break_line=pause["line"], paused_at_s=stamp,
                script_worker_pid=pid, running_during_layout_change=True,
                edited_source_undo_breakpoints_and_focus_cursor_preserved=True,
                selected_commands=["programming","观察","joint target","RGB-D"],
                hidden_dirty_project_switch_cancelled=True, fresh_editor_on_open=True)


if __name__=="__main__":
    app = W.QApplication([])
    app.setQuitOnLastWindowClosed(False)
    with TemporaryDirectory() as tmp:
        result = check(Path(tmp))
    output = json.dumps(result,indent=2,ensure_ascii=False)
    (ROOT/"evidence/workspace.json").write_text(output+"\n",encoding="utf8")
    print(output)
