"""用两个文件的真脚本验证步入、步出、辅助模块断点和调用者快照。"""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from desktop import await_condition
from studio.project import Project
from studio.ui import MainWindow


HELPER='''def inner(x):
    doubled = x * 2
    return doubled + 0.01

def outer(x):
    bias = 0.01
    value = inner(x + bias)
    return value
'''
MAIN='''from motion_helpers import outer
base = 0.12
target = outer(base)
arm.set_target("shoulder", target)
arm.wait(0.4)
print("目标和反馈", target, arm.joints()["shoulder"]["value"])
'''


def exercise(folder):
    p=Project.open(ROOT/"examples/bench").save_as(folder/"debug")
    helper=p.root/"scripts/motion_helpers.py"
    entry=p.root/"scripts/双文件试车.py"
    helper.write_text(HELPER,encoding="utf8")
    entry.write_text(MAIN,encoding="utf8")
    host=MainWindow(p)
    host.show()
    editor=host.show_tool("editor")
    editor.open_path(entry)
    editor.set_breakpoints([3])
    def step(key,modifier=C.Qt.KeyboardModifier.NoModifier):
        source=editor.sources.stack.currentWidget()
        editor.raise_()
        editor.activateWindow()
        source.setFocus()
        QTest.keyClick(source,key,modifier)
    def paused(path,line):
        def check():
            value=host.runner.debug_pause
            return value and Path(value["file"])==path and value["line"]==line and editor.sources.stack.currentWidget().paused_line==line
        await_condition(check,f"未暂停在 {path.name}:{line}",25)
        return host.runner.debug_pause
    editor.actions["run"].trigger()
    first=paused(entry,3)
    assert len(first["stack"])==1 and not editor.actions["out"].isEnabled()
    step(C.Qt.Key.Key_F11)
    outer=paused(helper,6)
    assert len(outer["stack"])==2 and editor.sources.helper.isReadOnly()
    frozen=host.session.clock
    old_source=editor.sources.helper.toPlainText()
    # Local disk may change while debugging. The original running source remains visible and read-only.
    helper.write_text("# 磁盘有另一个版本\n"+HELPER,encoding="utf8")
    step(C.Qt.Key.Key_F10)
    paused(helper,7)
    step(C.Qt.Key.Key_F11)
    inner=paused(helper,2)
    assert len(inner["stack"])==3 and inner["locals"]["x"]=="0.13"
    assert editor.sources.helper.toPlainText()==old_source
    editor.sources.frames.setCurrentIndex(1)
    assert "bias = 0.01" in editor.debug_vars.toPlainText() and editor.sources.helper.paused_line==7
    editor.sources.frames.setCurrentIndex(2)
    assert editor.sources.stack.currentWidget() is editor.code and editor.code.paused_line==3
    assert "base = 0.12" in editor.debug_vars.toPlainText() and editor.code.toPlainText()==MAIN
    editor.sources.frames.setCurrentIndex(0)
    assert host.session.clock==frozen and not editor.code.document().isModified()
    cur=G.QTextCursor(editor.sources.helper.document().findBlockByNumber(2))
    editor.sources.helper.setTextCursor(cur)
    step(C.Qt.Key.Key_F9)
    assert editor.project_breakpoints()[helper]==[3]
    step(C.Qt.Key.Key_F10)
    hit=paused(helper,3)
    assert hit["locals"]["doubled"]=="0.26"
    editor.resize(900,650)
    QTest.qWait(55)
    assert editor.grab().save(str(ROOT/"evidence/project-debugger.png"))
    step(C.Qt.Key.Key_F11,C.Qt.KeyboardModifier.ShiftModifier)
    paused(helper,8)
    step(C.Qt.Key.Key_F11,C.Qt.KeyboardModifier.ShiftModifier)
    paused(entry,4)
    step(C.Qt.Key.Key_F5)
    await_condition(lambda:not host.runner.active and not editor.code.isReadOnly(),"双文件程序未完成")
    assert "目标和反馈" in editor.output.toPlainText()
    assert helper.read_text("utf8").startswith("# 磁盘有另一个版本")
    assert abs(host.session.joints()["shoulder"]["value"]-.27)<.02
    events=[json.loads(s) for s in host.runner.last_record.read_text("utf8").splitlines()]
    locations=[(Path(e["file"]).name,e["line"]) for e in events if e.get("event")=="debug_pause"]
    assert "doubled" not in "\n".join(json.dumps(e) for e in events if e.get("event")=="debug_pause")
    helper.write_text(HELPER,encoding="utf8")
    editor.set_breakpoints([])
    assert list(editor.project_breakpoints())==[helper]
    # The main window Run button must honor a helper-only breakpoint.
    index=host.scripts.findData("scripts/"+entry.name)
    assert index>=0
    host.scripts.setCurrentIndex(index)
    host._run_selected()
    paused(helper,3)
    host._transport("stop")
    assert host.close()
    return dict(stops=locations,stack_depth=len(inner["stack"]),source_snapshot_survived_external_edit=True,
                helper_only_breakpoint=True,stepping_skips_non_project=True,feedback_target_rad=.27)


if __name__=="__main__":
    app=W.QApplication([])
    with TemporaryDirectory() as tmp:
        data=exercise(Path(tmp))
    out=json.dumps(data,indent=2,ensure_ascii=False)
    (ROOT/"evidence/project-debugger.json").write_text(out+"\n",encoding="utf8")
    print(out)
