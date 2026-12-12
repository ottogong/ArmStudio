"""首次启动后只用按键从任务选择进入个人 Python、手柄、视觉和空工程。"""
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic

os.environ.setdefault("QT_SCALE_FACTOR","1.5")
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.project import Project
from studio.ui import MainWindow
from studio.workbench_examples import personal_script


def wait(predicate,label):
    end=monotonic()+14
    while not predicate():
        if monotonic()>end: raise AssertionError(label)
        QTest.qWait(20)


def keyboard(key,mods=C.Qt.KeyboardModifier.NoModifier):
    focus=W.QApplication.focusWidget()
    assert focus is not None,("无键盘焦点",key)
    QTest.keyClick(focus,key,mods)
    QTest.qWait(20)


def digest(folder):
    return {f.name:sha256(f.read_bytes()).hexdigest() for f in (folder/"scripts").glob("*.py")}


def run(tmp):
    K,M=C.Qt.Key,C.Qt.KeyboardModifier
    project=Project.open(ROOT/"examples/bench")
    src_before=digest(project.root)
    manifest=(project.root/"project.json").read_bytes()
    host=MainWindow(project)
    host.resize(768,495); host.show(); host.activateWindow()
    QTest.qWait(120)
    starter=host.findChild(W.QToolButton,"newExperiment")
    assert starter.isVisible() and host.rect().contains(starter.mapTo(host,starter.rect().center()))
    assert host.grab().save(str(ROOT/"evidence/first-experiment-start.png"))
    # Keyboard-only after startup; the parent folder path includes a space.
    parent=tmp/"workspace data"
    parent.mkdir()
    def open_gallery():
        QTest.qWait(60)
        keyboard(K.Key_N,M.ControlModifier|M.ShiftModifier)
        wait(lambda:getattr(host,"_example_library",None) is not None
             and host._example_library.isVisible(),"Ctrl+Shift+N 未打开实验选择")
        d=host._example_library
        assert d.personal and W.QApplication.focusWidget() in (d.nav,d.compact),W.QApplication.focusWidget()
        return d
    def select(d,key):
        keyboard(K.Key_Home)
        for _ in range(next(i for i,e in enumerate(d.entries) if e["id"]==key)):
            keyboard(K.Key_Down)
        assert d.entry["id"]==key
    def value(d,shortcut,control,text):
        keyboard(shortcut,M.AltModifier)
        assert W.QApplication.focusWidget() is control,(W.QApplication.focusWidget(),control.objectName())
        keyboard(K.Key_A,M.ControlModifier)
        QTest.keyClicks(control,text)
        assert control.text()==text
    def submit():
        keyboard(K.Key_C,M.AltModifier)
        QTest.qWait(150)
    def named(d,s):
        value(d,K.Key_N,d.project_name,s)
    d=open_gallery()
    select(d,"v1")
    key_route=d.experiment.currentData()
    assert tuple(key_route)==("tool","gamepad")
    keyboard(K.Key_Escape)
    assert not d.isVisible() and host.project.root==project.root
    d=open_gallery();select(d,"bench")
    assert tuple(d.experiment.currentData())==("fresh","")
    occupied=parent/"Taken"; occupied.mkdir()
    marker=occupied/"original.txt"; marker.write_text("keep")
    named(d,"Taken")
    value(d,K.Key_L,d.parent_path,str(parent))
    submit()
    assert d.isVisible() and marker.read_text()=="keep" and "同名" in d.status.text(),(d.status.text(),d.isVisible(),d.clone.isEnabled(),d.clone.shortcut().toString(),W.QApplication.activeWindow())
    assert host.project.root==project.root
    named(d,"My first experiment")
    assert d.grab().save(str(ROOT/"evidence/first-experiment-choose.png"))
    submit()
    wait(lambda:"editor" in host.workbenches and not d.isVisible(),"个人代码未打开："+d.status.text())
    ed=host.workbenches["editor"]; owned=parent/"My first experiment"
    assert host.project.root==owned and ed.path==owned/"scripts/my_experiment.py" and ed.isVisible()
    assert host.project.data["name"]==owned.name and host.workspace.mode=="program"
    assert host.session.clock==0 and not host.runner.active
    QTest.qWait(50)
    # The actual editor should receive the next F5 without an extra mouse click.
    assert W.QApplication.focusWidget() is ed.code,W.QApplication.focusWidget()
    keyboard(K.Key_F5)
    wait(lambda:not host.runner.active and "脚本完成" in ed.output.toPlainText(),"个人脚本 F5")
    assert "工程关节" in ed.output.toPlainText() and "末端 XYZ" in ed.output.toPlainText()
    keyboard(K.Key_End,M.ControlModifier)
    QTest.keyClicks(ed.code,"# this is my unsaved note")
    assert ed.code.document().isModified()
    d=open_gallery();d.resize(425,440)
    QTest.qWait(65)
    assert d.compact.isVisible() and W.QApplication.focusWidget() is d.compact
    select(d,"v1")
    assert d.project_name.text()=="我的 B125 手柄实验"
    assert not d.scroll.horizontalScrollBar().isVisible()
    named(d,"Pad trial")
    stamp=host.session.clock
    seen=[]
    def modal(cancel):
        def resolve():
            box=W.QApplication.activeModalWidget()
            if not isinstance(box,W.QMessageBox):
                C.QTimer.singleShot(10,resolve); return
            seen.append(box.windowTitle())
            QTest.keyClick(box,K.Key_Escape if cancel else K.Key_Return)
        C.QTimer.singleShot(10,resolve)
    modal(True)
    submit()
    assert host.project.root==owned and host.session.clock==stamp and ed.code.document().isModified()
    assert not (parent/"Pad trial").exists() and "取消" in d.status.text() and d.isVisible()
    wait(lambda:W.QApplication.activeWindow() is d,"取消后实验选择窗口失去键盘焦点")
    modal(False)
    submit()
    wait(lambda:"gamepad" in host.workbenches and not d.isVisible(),"手柄工具未打开")
    assert host.project.root==parent/"Pad trial" and host.workbenches["gamepad"].jog.phase=="off"
    assert "this is my unsaved note" in (owned/"scripts/my_experiment.py").read_text(encoding="utf8")
    assert host.session.clock==0 and not host.runner.active
    d=open_gallery()
    select(d,"vision");named(d,"Vision trial")
    assert d.grab().save(str(ROOT/"evidence/first-experiment-small.png"))
    submit()
    wait(lambda:"instruments" in host.workbenches and not d.isVisible(),"视觉仪器未打开")
    instrument=host.workbenches["instruments"]
    wait(lambda:instrument.frame is not None,"没有真实相机帧")
    assert host.project.root==parent/"Vision trial" and host.workspace.mode=="observe"
    image_shape=list(instrument.frame["bgr"].shape)
    d=open_gallery();select(d,"vision_target");named(d,"Board trial");submit()
    wait(lambda:"vision" in host.workbenches and not d.isVisible(),"棋盘实验副本未打开视觉实验室")
    assert host.project.root==parent/"Board trial" and set(host.session.joints())=={"shoulder","elbow"}
    assert next((host.project.root/"vision/world").glob("*.json")).is_file()
    assert next((host.project.root/"vision/planes/images").glob("*.png")).is_file()
    d=open_gallery();select(d,"blank");named(d,"Empty trial");submit()
    assert host.project.root==parent/"Empty trial" and not host.session.joints() and not host.project.data["scripts"]
    assert tuple(seen)==("未保存的脚本","未保存的脚本"),seen
    # An unregistered existing personal filename in a template must survive the staged initializer.
    fixture=project.save_as(tmp/"template")
    existing=fixture.root/"scripts/my_experiment.py";existing.write_text("# preserve this",encoding="utf8")
    generated=[]
    other=fixture.save_as(tmp/"collision",prepare=lambda p:generated.append(personal_script(p)))
    assert generated==["scripts/my_experiment_2.py"] and other.data["scripts"][0]==generated[0]
    assert (other.root/"scripts/my_experiment.py").read_bytes()==existing.read_bytes()
    empty=tmp/"keep_empty"
    empty.mkdir()
    def fail_after_write(clone):
        personal_script(clone)
        raise ValueError("test staged failure")
    try:
        fixture.save_as(empty,prepare=fail_after_write)
    except ValueError as exc:
        assert str(exc)=="test staged failure"
    else:
        raise AssertionError("未报告暂存失败")
    assert empty.is_dir() and not any(empty.iterdir())
    assert not (fixture.root/"scripts/my_experiment_2.py").exists()
    assert digest(project.root)==src_before and (project.root/"project.json").read_bytes()==manifest
    assert host.close()
    return dict(dpr=d.devicePixelRatioF(),startup_width=768,narrow_gallery_width=425,keyboard_only=True,
                busy_name_preserved=True,cancel_kept_source_and_created_no_destination=True,
                python_file="scripts/my_experiment.py",explicit_F5=True,
                gamepad_source="V1_B125",gamepad_armed=False,vision_bgr_shape=image_shape,
                chessboard_copy_includes_reference_and_world_measurements=True,
                blank_project_joints=0,filename_collision_generated=generated[0],
                failed_initialization_preserved_empty_destination=True,
                bundled_scripts_and_manifest_unchanged=True)


if __name__=="__main__":
    app=W.QApplication([])
    app.setQuitOnLastWindowClosed(False)
    with TemporaryDirectory() as temp:
        result=run(Path(temp))
    (ROOT/"evidence/first-experiment.json").write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n",encoding="utf8")
    print(json.dumps(result,ensure_ascii=True,indent=2))
