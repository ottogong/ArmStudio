"""Exercise the real project menu, migration, guarded copy, existing edits and deliberate F5."""
import json
import os
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from time import monotonic,sleep
from unittest.mock import patch

os.environ.setdefault("QT_SCALE_FACTOR","1.5")
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.project import Project
from studio.ui import MainWindow
from studio.workbench_examples import ExamplesDialog,load_catalog


def wait(test,note):
    t=monotonic()
    while not test():
        if monotonic()-t>35:raise AssertionError(note)
        QTest.qWait(20)
        sleep(.001)


def modal_answer(choice,seen):
    def answer():
        box=W.QApplication.activeModalWidget()
        if not isinstance(box,W.QMessageBox):
            C.QTimer.singleShot(20,answer)
            return
        seen.append(box.windowTitle())
        box.button(choice).click()
    C.QTimer.singleShot(20,answer)


def experiment(d,kind,value):
    idx=next(i for i in range(d.experiment.count()) if tuple(d.experiment.itemData(i))==(kind,value))
    d.experiment.setCurrentIndex(idx)


def check(folder):
    user=Project.open(ROOT/"examples/bench").save_as(folder/"user")
    host=MainWindow(user)
    host.show()
    chooser=host.findChild(G.QAction,"action_examples")
    def open_library():
        chooser.trigger()
        d=host._example_library
        wait(d.isVisible,"示例库未打开")
        return d
    dlg=open_library()
    expected={"bench","r2","vision","slides","v1","vision_target","pose_stage","v2_j1_j2"}
    assert {entry['id'] for entry in dlg.entries}==expected and dlg.nav.count()==len(expected)
    seen=[]
    sources={}
    for i,e in enumerate(dlg.entries):
        dlg.select(i)
        assert not dlg.preview.frame.isNull() and dlg.project.root==(ROOT/e["project"]).parent
        assert dlg.experiment.currentData() and dlg.model.text() and dlg.objects.text() and dlg.guide.text()
        if e["id"]=="v2_j1_j2":
            experiment(dlg,"script","scripts/02_transmission.py")
            assert dlg.experiment.currentText()=="编辑脚本 · 裸臂传动 · 限速与限矩（0 g）"
        sources[e["id"]]=dict(preview_bytes=e["image"].stat().st_size,joints=dlg.model.text(),scene=dlg.objects.text())
    dlg.select(1)
    dlg.resize(850,625)
    QTest.qWait(100)
    assert dlg.nav.isVisible() and dlg.grab().save(str(ROOT/"evidence/example-library.png"))
    dlg.resize(420,390)
    QTest.qWait(100)
    assert dlg.compact.isVisible() and not dlg.nav.isVisible()
    dlg.compact.setCurrentIndex(2)
    assert dlg.scroll.verticalScrollBar().maximum()>0 and dlg.clone.isVisible()
    assert not dlg.scroll.horizontalScrollBar().isVisible()
    assert dlg.grab().save(str(ROOT/"evidence/example-library-compact.png"))
    assert host.project.root==user.root and not host.runner.active
    dlg.resize(840,620)
    dlg.select(0)
    original=(ROOT/"examples/bench/scripts/02_trajectory.py").read_bytes()
    editor=host.show_tool("editor")
    old_path=editor.path
    editor.code.appendPlainText("# keep this user's edit")
    assert editor.code.document().isModified()
    dlg.raise_()
    dlg.activateWindow()
    experiment(dlg,"script","scripts/02_trajectory.py")
    with patch.object(W.QFileDialog,"getExistingDirectory",return_value=""):
        dlg.clone.click()
    assert host.project.root==user.root
    occupied=folder/"occupied"
    occupied.mkdir()
    (occupied/"mine.txt").write_text("keep",encoding="utf8")
    with patch.object(W.QFileDialog,"getExistingDirectory",return_value=str(occupied)):
        dlg.clone.click()
    assert "空目录" in dlg.status.text() and (occupied/"mine.txt").read_text()=="keep"
    assert editor.isVisible() and editor.code.document().isModified()
    dest=folder/"new-copy"
    dest.mkdir()
    modal_answer(W.QMessageBox.StandardButton.Cancel,seen)
    with patch.object(W.QFileDialog,"getExistingDirectory",return_value=str(dest)):
        dlg.clone.click()
    assert host.project.root==user.root and not list(dest.iterdir()) and editor.code.document().isModified()
    modal_answer(W.QMessageBox.StandardButton.Save,seen)
    with patch.object(W.QFileDialog,"getExistingDirectory",return_value=str(dest)):
        dlg.clone.click()
    assert "keep this user's edit" in old_path.read_text(encoding="utf8")
    assert host.project.root==dest and Project.open(dest).root==dest
    assert host.workbenches["editor"].path==dest/"scripts/02_trajectory.py"
    assert not host.runner.active and host.session.clock==0 and not dlg.isVisible()
    assert (dest/"vision/outline.py").is_file()
    # There is deliberately no automatic execution. Exercise the normal Run button on the new copy.
    QTest.mouseClick(host.run_btn,C.Qt.MouseButton.LeftButton)
    wait(lambda:not host.runner.active,"普通运行未结束")
    assert "脚本完成" in host.console.toPlainText() and host.session.clock>0
    finished_time=host.session.clock
    ed=host.workbenches["editor"]
    ed.code.appendPlainText("# unsaved same-project edit")
    dlg=open_library()
    assert dlg.current.isVisible()
    experiment(dlg,"script","scripts/03_push.py")
    # Same-project navigation opens another tab. Cancellation and discard
    # belong to closing the modified tab, not selecting a second script.
    saved=(dest/"scripts/02_trajectory.py").read_bytes()
    with patch.object(W.QMessageBox,"question",side_effect=AssertionError("unexpected close prompt")):
        dlg.current.click()
    assert ed.path==dest/"scripts/03_push.py" and not host.runner.active
    assert host.scripts.currentData()=="scripts/03_push.py"
    draft=ed.tabs.find(dest/"scripts/02_trajectory.py")
    assert draft>=0 and ed.tabs.tabData(draft).document.isModified()
    modal_answer(W.QMessageBox.StandardButton.Cancel,seen)
    ed.tabs.close_page(draft)
    assert ed.path==dest/"scripts/02_trajectory.py" and ed.code.document().isModified()
    assert "# unsaved same-project edit" in ed.code.toPlainText()
    assert (dest/"scripts/02_trajectory.py").read_bytes()==saved
    ed.tabs.setCurrentIndex(ed.tabs.find(dest/"scripts/03_push.py"))
    modal_answer(W.QMessageBox.StandardButton.Discard,seen)
    ed.tabs.close_page(draft)
    assert ed.tabs.find(dest/"scripts/02_trajectory.py")==-1
    assert (dest/"scripts/02_trajectory.py").read_bytes()==saved
    assert ed.path==dest/"scripts/03_push.py" and not host.runner.active
    assert (ROOT/"examples/bench/scripts/02_trajectory.py").read_bytes()==original

    for index,key in [(1,"r2"),(2,"vision"),(3,"slides"),(4,"v1")]:
        dlg=open_library()
        dlg.select(index)
        dlg.original.click()
        assert host.project.root==dlg.personal_root() and host.project.root!=(ROOT/dlg.entries[index]["project"]).parent
        assert not host.runner.active and host.session.clock==0
        if key=="slides":
            assert host.workbenches["planning"].isVisible() and host.workbenches["planning"].execution is None
        elif key=="v1":
            assert host.workbenches["gamepad"].isVisible() and host.workbenches["gamepad"].jog.phase=="off"
        else:
            assert host.workbenches["editor"].path==host.project.root/dlg.entries[index]["first"]["script"]
    # Copy the assets and projects to a different location and open the catalogue from the new root.
    moved=folder/"relocated"
    shutil.copytree(ROOT/"assets/examples",moved/"assets/examples")
    for ent in load_catalog():
        Project.open(ent["file"]).save_as((moved/ent["project"]).parent)
    moved_library=ExamplesDialog(host,moved)
    for i,ent in enumerate(moved_library.entries):
        moved_library.select(i)
        assert moved_library.project.root.is_relative_to(moved) and not moved_library.preview.frame.isNull()
    moved_library.close()
    host.close()
    return dict(examples=sources,menu=True,scale_factor=os.environ["QT_SCALE_FACTOR"],narrow_width=420,
                narrow_details_scroll=True,folder_dialog_cancel=True,nonempty_preserved=True,
                unsaved_dialogs=seen,cancel_kept_destination_empty=True,saved_before_switch=True,
                current_copy_kept_unsaved_tab=True,tab_cancel_kept_text=True,discard_preserved_disk=True,
                copy_runs_only_after_click=True,
                explicit_run_time_s=finished_time,default_entry_points=len(dlg.entries),relocated_projects=len(dlg.entries))


if __name__=="__main__":
    app=W.QApplication([])
    app.setQuitOnLastWindowClosed(False)
    with TemporaryDirectory() as temp:
        os.environ["ARMSTUDIO_SETTINGS_DIR"]=str(Path(temp)/"用户设置")
        report=check(Path(temp))
    data=json.dumps(report,ensure_ascii=False,indent=2)
    (ROOT/"evidence/example-library.json").write_text(data+"\n",encoding="utf8")
    print(data)
