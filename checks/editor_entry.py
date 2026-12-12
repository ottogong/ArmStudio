"""两个同名 helper.py，经真实 Qt 快捷键、标准输入、跨文件断点与固定入口运行。"""
import json
import os
import py_compile
import importlib.util
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
os.environ.setdefault("QT_SCALE_FACTOR","1.5")
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from desktop import await_condition
from studio.editor_project_sources import SourcePicker
from studio.project import Project
from studio.ui import MainWindow


def run(tmp):
    root=tmp/"甲 机械臂"
    p=Project.open(ROOT/"examples/bench").save_as(root)
    lhs,rhs=[root/"scripts"/d/"helper.py" for d in ("左侧","右侧")]
    for path,text in ((lhs,"def angle():\n    return .12\n"),(rhs,"def angle():\n    return -.24\n")):
        path.parent.mkdir()
        path.write_text(text,encoding="utf8")
    main=root/"scripts/main.py"
    main.write_text('from 左侧 import helper as left\nfrom 右侧 import helper as right\n'
                    'note=input("试验名称")\narm.set_target("shoulder", left.angle())\n'
                    'arm.set_target("elbow", right.angle())\narm.wait(.35)\nprint("完成",note)\n',encoding="utf8")
    p.data["scripts"].append("scripts/main.py");p.save()
    initial=(root/"project.json").read_bytes()
    host=MainWindow(p)
    host.show()
    editor=host.show_tool("editor")
    editor.resize(475,440)
    host.script_clock.setChecked(True)
    K,M=C.Qt.Key,C.Qt.KeyboardModifier
    def focus():
        editor.raise_()
        editor.activateWindow()
        editor.code.setFocus()
        QTest.qWait(25)
    def shortcut(key,modifier=M.NoModifier):
        focus()
        QTest.keyClick(editor.code,key,modifier)
        QTest.qWait(25)
    def picker(select=None,create=None,screenshot=False):
        errors=[]
        def drive():
            dialog=W.QApplication.activeModalWidget()
            if dialog is None:
                C.QTimer.singleShot(15,drive)
                return
            try:
                assert isinstance(dialog,SourcePicker),dialog
                if create:
                    with patch.object(W.QFileDialog,"getSaveFileName",return_value=(str(create),"")):
                        QTest.mouseClick(dialog.create,C.Qt.MouseButton.LeftButton)
                else:
                    # Commit a Unicode substring using the same event Qt receives from an IME.
                    ev=G.QInputMethodEvent()
                    ev.setCommitString("helper.py" if screenshot else select)
                    W.QApplication.sendEvent(dialog.query,ev)
                    if screenshot:
                        assert dialog.list.count()==2
                        assert dialog.grab().save(str(ROOT/"evidence/editor-source-picker.png"))
                        idx=next(i for i in range(dialog.list.count()) if select in dialog.list.item(i).text())
                        for _ in range(idx):
                            QTest.keyClick(dialog.query,K.Key_Down)
                    else:
                        assert dialog.list.count()==1,(select,dialog.list.count())
                    QTest.keyClick(dialog.query,K.Key_Return)
            except BaseException as exc:
                errors.append(exc)
                if dialog: dialog.reject()
        C.QTimer.singleShot(80,drive)
        shortcut(K.Key_P,M.ControlModifier)
        if errors: raise errors[0]
    def choose_entry(label):
        control=editor.project_sources
        menu=control.menu
        selected=[]
        def choose():
            item=next(a for a in menu.actions() if a.text()==label)
            menu.setActiveAction(item)
            QTest.keyClick(menu,K.Key_Return)
            selected.append(True)
        C.QTimer.singleShot(55,choose)
        QTest.mouseClick(control.entry,C.Qt.MouseButton.LeftButton)
        await_condition(lambda:bool(selected),"未选择 F5 入口")
    def dirty_text(text):
        editor.code.selectAll()
        event=G.QInputMethodEvent();event.setCommitString(text)
        W.QApplication.sendEvent(editor.code,event)
        assert editor.code.document().isModified()
    def mark(line):
        editor.code.setTextCursor(G.QTextCursor(editor.code.document().findBlockByNumber(line-1)))
        shortcut(K.Key_F9)
    def wait_pause(file,line):
        await_condition(lambda:host.runner.debug_pause is not None and Path(host.runner.debug_pause["file"])==file
                           and host.runner.debug_pause["line"]==line,"未命中 "+str(file),20)
        editor.sync_debug()
    try:
        assert editor.project_sources.fixed is None
        picker("scripts/main.py")
        choose_entry("scripts/main.py")
        assert editor.project_sources.fixed=="scripts/main.py"
        picker("左侧/helper.py",screenshot=True)
        assert editor.path==lhs
        mark(2)
        picker("右侧/helper.py")
        assert editor.path==rhs and "右侧/helper.py" in editor.windowTitle()
        mark(2)
        dirty_text('def angle():\n    return -.28   # 实际试车\n')
        # Restore the current block's mark after replacing the full selection.
        editor.set_breakpoints([2])
        shortcut(K.Key_F5)
        await_condition(lambda:host.runner.input_request is not None,"等待入口的中文输入",20)
        assert "实际试车" in rhs.read_text("utf8") and not editor.code.document().isModified()
        inputbox=editor.script_input.field
        event=G.QInputMethodEvent();event.setCommitString("双模块试车")
        W.QApplication.sendEvent(inputbox,event)
        QTest.keyClick(inputbox,K.Key_Return)
        wait_pause(lhs,2)
        assert "左侧/helper.py" in editor.debug_location.text() and not editor.project_sources.entry.isEnabled()
        assert len(host.runner.debug_pause["stack"])>=2
        shortcut(K.Key_F5)
        wait_pause(rhs,2)
        assert editor.sources.stack.currentWidget() is editor.code and "右侧/helper.py" in editor.debug_location.text()
        QTest.qWait(75)
        assert editor.grab().save(str(ROOT/"evidence/editor-pinned-entry.png"))
        shortcut(K.Key_F5)
        await_condition(lambda:not host.runner.active,"入口程序没有结束",20)
        state=host.session.joints()
        assert abs(state["shoulder"]["target"]-.12)<1e-10 and abs(state["elbow"]["target"]+.28)<1e-10
        assert abs(state["elbow"]["value"]+.28)<.03 and "完成 双模块试车" in editor.output.toPlainText()
        assert (root/"project.json").read_bytes()==initial and editor.path==rhs
        renamed=main.with_suffix(".moved")
        main.rename(renamed)
        try:
            shortcut(K.Key_F5)
            assert not host.runner.active and "已移动或删除" in host.console.toPlainText()
        finally:
            renamed.rename(main)
        # Subsequent ordinary run can still be stopped while waiting on input.
        shortcut(K.Key_F5)
        await_condition(lambda:host.runner.input_request is not None,"第二次等待输入",20)
        shortcut(K.Key_F5,M.ShiftModifier)
        await_condition(lambda:not host.runner.active,"中止未返回")
        old_markers={str(a.relative_to(root)):b for a,b in editor.project_breakpoints().items()}
        helper=root/"scripts/右侧/新模块.py"
        picker(create=helper)
        assert editor.path==helper and helper.read_bytes()==b""
        dirty_text('print("显式选中自己的辅助文件")\n')
        shortcut(K.Key_S,M.ControlModifier)
        assert helper.read_text("utf8").startswith("print") and (root/"project.json").read_bytes()==initial
        choose_entry("固定当前编辑文件为入口")
        assert editor.project_sources.fixed=="scripts/右侧/新模块.py"
        moved=helper.with_name("新名.py")
        helper.rename(moved)
        picker("右侧/helper.py")
        shortcut(K.Key_F5)
        assert not host.runner.active and "已移动或删除" in host.console.toPlainText()
        picker("右侧/新名.py")
        choose_entry("固定当前编辑文件为入口")
        shortcut(K.Key_F5)
        await_condition(lambda:not host.runner.active,"新入口未完成",20)
        assert "显式选中自己的辅助文件" in editor.output.toPlainText()
        # Force the same size and whole-second mtime to reproduce a valid-looking stale pyc.
        old=rhs.read_text("utf8").replace("-.28","-.27")
        rhs.write_text(old,encoding="utf8")
        py_compile.compile(str(rhs),doraise=True,invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP)
        stamp=rhs.stat().st_mtime_ns
        editor.open_path(rhs)
        dirty_text(old.replace("-.27","-.31"))
        from studio.project import atomic_write
        def same_second(path,raw,**options):
            atomic_write(path,raw,**options)
            os.utime(path,ns=(stamp,stamp))
        with patch("studio.editor_storage.atomic_write",side_effect=same_second):
            shortcut(K.Key_S,M.ControlModifier)
        spec=importlib.util.spec_from_file_location("cache_check",rhs)
        fresh=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fresh)
        assert fresh.angle()==-.31
        other=Project.create(tmp/"乙")
        assert host.open_project(other.root)
        second=host.show_tool("editor")
        assert second.project_sources.fixed is None
        assert host.open_project(root)
        again=host.show_tool("editor")
        assert again.project_sources.fixed=="scripts/右侧/新名.py"
        again.project_sources.select(None)
        assert (root/"project.json").read_bytes()==initial
        return dict(fixed_entry="scripts/main.py",cross_file_breakpoints=old_markers,input="双模块试车",
                    target_rad=[state["shoulder"]["target"],state["elbow"]["target"]],
                    observed_rad=[state["shoulder"]["value"],state["elbow"]["value"]],
                    helper_modules_registered=False,fixed_entry_did_not_modify_manifest=True,
                    missing_pin_stops_before_execution=True,relocated_unregistered_entry=True,
                    pinned_entry_per_project=True,same_second_same_size_edit_loaded=True,
                    ordinary_stop=True,scale=again.devicePixelRatioF())
    finally:
        host.close()


if __name__=="__main__":
    app=W.QApplication([])
    app.setQuitOnLastWindowClosed(False)
    font=G.QFontDatabase.addApplicationFont(str(Path(os.environ["WINDIR"])/"Fonts/msyh.ttc"))
    if font>=0: app.setFont(G.QFont(G.QFontDatabase.applicationFontFamilies(font)[0],9))
    with TemporaryDirectory() as d:
        temp=Path(d);os.environ["ARMSTUDIO_SETTINGS_DIR"]=str(temp/"设置")
        data=run(temp)
    (ROOT/"evidence/editor-entry.json").write_text(json.dumps(data,ensure_ascii=False,indent=2)+"\n",encoding="utf8")
    print(json.dumps(data,ensure_ascii=True))
