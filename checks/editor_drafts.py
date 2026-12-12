"""杀掉一个真正的 Qt 编辑进程，再从相同工程恢复；所有草稿写入临时用户目录。"""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic,sleep
from unittest.mock import patch

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from desktop import await_condition
from studio.editor_drafts import DraftChooser,DraftStore
from studio.project import Project,atomic_write
from studio.ui import MainWindow

TEXT='arm.set_target("shoulder", 0.17)\narm.wait(0.4)\nprint("成功恢复", arm.joints()["shoulder"]["value"])\n'
OLD='print("旧版本")\n'


def launch(folder):
    host=MainWindow(Project.open(folder/"工程"))
    host.draft_directory=folder/"用户缓存"
    host.show()
    return host,host.show_tool("editor")


def abandoned(folder,untitled=False):
    app=W.QApplication([])
    host,ed=launch(folder)
    if untitled:
        ed.new()
    else:
        ed.open_path(host.project.root/"scripts"/"试验.py")
    ed.code.selectAll()
    ed.code.insertPlainText(TEXT)
    ed.set_breakpoints([2])
    def ready():
        if (folder/"crash-now").exists():
            os._exit(71)
        if ed.drafts.store.path.exists() and not (folder/"ready").exists():
            atomic_write(folder/"ready",str(ed.drafts.store.path).encode("utf8"))
    timer=C.QTimer()
    timer.timeout.connect(ready)
    timer.start(50)
    C.QTimer.singleShot(45000,lambda:os._exit(72))
    app.exec()


def kill_after_write(folder,untitled=False):
    marker=folder/"ready"
    marker.unlink(missing_ok=True)
    (folder/"crash-now").unlink(missing_ok=True)
    child=subprocess.Popen([sys.executable,str(Path(__file__).resolve()),"--child",str(folder),"new" if untitled else "open"])
    try:
        start=monotonic()
        while not marker.exists():
            if child.poll() is not None or monotonic()-start>30:
                raise AssertionError("子编辑器未写入恢复文件")
            sleep(.05)
        # Active editors have separate locks, so a running instance never appears as a recovery candidate.
        store=DraftStore(folder/"工程",folder/"用户缓存")
        assert not store.available()
        record=Path(marker.read_text("utf8"))
        assert store.read(record)["text"]==TEXT
    finally:
        (folder/"crash-now").touch()
        code=child.wait(35)
        assert code==71,f"测试编辑进程以 {code} 退出（预期为模拟中断的 71）"
    await_condition(lambda:any(i[0]==record for i in store.available()),"崩溃进程的草稿未解锁")
    return record


def run(folder):
    p=Project.open(ROOT/"examples/bench").save_as(folder/"工程")
    src=p.root/"scripts"/"试验.py"
    src.write_text(OLD,encoding="utf8")
    record=kill_after_write(folder)
    assert src.read_text("utf8")==OLD
    host,ed=launch(folder)
    assert ed.drafts.action.isVisible()
    def recover(conflict=False,shot=False):
        report={}
        def choose():
            dlg=W.QApplication.activeModalWidget()
            if not isinstance(dlg,DraftChooser):
                report["error"]="未打开恢复窗口"
                return
            report["preview"]=dlg.preview.toPlainText()
            report["message"]=dlg.note.text()
            if shot:
                assert dlg.grab().save(str(ROOT/"evidence/editor-recovery.png"))
            dlg.open.click()
        C.QTimer.singleShot(50,choose)
        ed.drafts.action.trigger()
        assert report["preview"]==TEXT and ("另存" if conflict else "匹配") in report["message"],report
    recover(shot=True)
    assert ed.path==src and ed.code.toPlainText()==TEXT and ed.code.document().isModified()
    assert ed.breakpoints()==[2] and not record.exists() and ed.drafts.store.path.exists()
    ed.set_breakpoints([])
    ed.actions["run"].trigger()
    await_condition(lambda:not host.runner.active,"恢复草稿 F5 未结束")
    assert "成功恢复" in ed.output.toPlainText() and src.read_text("utf8")==TEXT
    assert not ed.drafts.store.path.exists()
    assert host.close()
    src.write_text(OLD,encoding="utf8")
    record=kill_after_write(folder)
    newer='print("磁盘独立更改")\n'
    src.write_text(newer,encoding="utf8")
    host,ed=launch(folder)
    recover(conflict=True)
    assert ed.path is None and src.read_text("utf8")==newer and ed.drafts.default_name=="试验-恢复.py"
    new_path=p.root/"scripts"/"试验-恢复.py"
    with patch.object(W.QFileDialog,"getSaveFileName",return_value=(str(new_path),"")):
        assert ed.save()
    assert new_path.read_text("utf8")==TEXT and src.read_text("utf8")==newer
    assert host.close()
    record=kill_after_write(folder,untitled=True)
    host,ed=launch(folder)
    recover(conflict=True)
    assert ed.path is None
    with patch.object(W.QMessageBox,"question",return_value=W.QMessageBox.StandardButton.Cancel):
        assert not ed.close() and ed.drafts.store.path.exists()
    with patch.object(W.QMessageBox,"question",return_value=W.QMessageBox.StandardButton.Discard):
        assert ed.close()
    assert not ed.drafts.store.path.exists() and not ed.drafts.store.available()
    assert host.close()
    return dict(actual_abrupt_processes=3,active_process_hidden=True,recovered_text_and_breakpoints=True,
                original_untouched_until_save=True,changed_source_restored_as_new=True,untitled_recovered=True,
                cancel_keeps_draft=True,saved_and_discarded_records_cleared=True,f5_verified=True)


if __name__=="__main__":
    if len(sys.argv)>1 and sys.argv[1]=="--child":
        abandoned(Path(sys.argv[2]),sys.argv[3]=="new")
    else:
        app=W.QApplication([])
        with TemporaryDirectory() as tmp:
            report=run(Path(tmp))
        output=json.dumps(report,indent=2,ensure_ascii=False)
        (ROOT/"evidence/editor-recovery.json").write_text(output+"\n",encoding="utf8")
        print(output)
