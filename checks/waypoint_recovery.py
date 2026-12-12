"""Recover a real V2 waypoint table after an abrupt, test-only GUI process exit."""
import argparse
import ctypes as ct
from ctypes import wintypes as wt
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

HERE=Path(__file__).resolve()
ROOT=HERE.parents[1]
sys.path[:0]=[str(ROOT),str(HERE.parent)]
from PySide6 import QtCore as C, QtWidgets as W
from studio.project import Project
from studio.ui import MainWindow


def table_at(folder,create=False):
    src=folder/"个人 V2"
    proj=(Project.open(ROOT/"examples/V2_J1_J2").save_as(src) if create else Project.open(src))
    h=MainWindow(proj)
    h.physics_timer.stop()
    h.display_timer.stop()
    h.show()
    t=h.show_tool("waypoints",draft=True)
    return h,t


def child(folder):
    app=W.QApplication([])
    host,t=table_at(folder,True)
    def prepare():
        q=t.start_pose.copy()
        t.append_targets(q)
        src=t.project.root/"motions"/"两点.waypoints.json"
        assert t.save_path(src)
        t.append_targets({**q,"J1":q["J1"]+.098765432109876})
        # The click that stores the second point has already returned. No timer tick yet.
        d=t.drafts.store.read(t.drafts.store.path)
        assert len(d["rows"])==2 and d["rows"][1][1][2]==q["J1"]+.098765432109876
        t.table.item(0,1).setText("改到一半")
        def fail():
            try:
                data=t.drafts.store.read(t.drafts.store.path)
                assert data["rows"][0][1][0]=="改到一半"
                (folder/"ready.json").write_text(json.dumps(dict(hash=sha256(src.read_bytes()).hexdigest(),
                    path=str(t.drafts.store.path),pid=os.getpid())),encoding="utf8")
            except BaseException:
                os._exit(80)
            os._exit(67)  # Only this child and its temporary copy; no closeEvent or cleanup.
        C.QTimer.singleShot(700,fail)
    C.QTimer.singleShot(60,prepare)
    return app.exec()


def exercise(folder):
    from portable_gui_launcher import PrivateDesktop
    os.environ["ARMSTUDIO_SETTINGS_DIR"]=str(folder/"本地设置")
    env=dict(os.environ,QT_QPA_PLATFORM="windows",PYTHONUTF8="1")
    with PrivateDesktop() as desk:
        exe=Path(sys.executable).with_name("pythonw.exe")
        desk.start(exe,["-B","-X","utf8",HERE,"--child",folder],folder,env)
        assert desk.kernel.WaitForSingleObject(desk.proc,24000)==0
        code=wt.DWORD()
        desk.kernel.GetExitCodeProcess(desk.proc,ct.byref(code))
        assert code.value==67,code.value
    ready=json.loads((folder/"ready.json").read_bytes())
    app=W.QApplication.instance() or W.QApplication([])
    host,t=table_at(folder)
    store=t.drafts.store
    src=host.project.root/"motions"/"两点.waypoints.json"
    assert sha256(src.read_bytes()).hexdigest()==ready["hash"]
    f=Path(ready["path"])
    assert t.drafts.refresh()[0][0]==f and not t.recover_btn.isHidden()
    damaged=f.with_name("damaged.json")
    damaged.write_bytes(b'{"')
    assert [row[0] for row in store.available()]==[f]
    # A second live editor must never claim the active file. A model mismatch must preserve it.
    hold=store.claim(f)
    assert not t.drafts.restore(f) and f.exists()
    hold.unlock()
    original=f.read_bytes()
    d=json.loads(original)
    d["model"]="0"*64
    f.write_text(json.dumps(d),"utf8")
    assert not t.drafts.restore(f) and f.exists() and not t.dirty
    f.write_bytes(original)
    # Simulate a separate legitimate file change while the machine was down.
    src.write_bytes(src.read_bytes()+b"\n")
    later=src.read_bytes()
    assert t.drafts.restore(f) and not f.exists() and t.path is None
    assert t.dirty and t.table.rowCount()==2 and t.table.currentRow()==1
    assert t.table.item(0,1).text()=="改到一半" and not t.execute_btn.isEnabled()
    expected=json.loads(original)["rows"][1][1][2]
    t.table.item(0,1).setText(t.table.item(0,1).data(C.Qt.UserRole)[0])
    assert t.plan().points[1][1]["J1"]==expected and t.execute_btn.isEnabled()
    assert not t.save_path(src) and src.read_bytes()==later
    other=store.__class__(host.project.root,host.recent.profile/"waypoint-drafts")
    assert not other.available() and store.path.exists()
    with patch.object(W.QMessageBox,"question",return_value=W.QMessageBox.Cancel):
        assert not t.close() and t.dirty and store.path.exists()
    dst=src.with_name("恢复副本.waypoints.json")
    assert t.save_path(dst) and not store.path.exists() and src.read_bytes()==later
    # Undo the only uncommitted edit. It must remove its own recovery file.
    q=t.plan().points[-1][1]
    t.append_targets(q,check_route=True)
    assert store.path.exists()
    host.tip_drag.strip.undo.trigger()
    assert not t.dirty and not store.path.exists()
    t.append_targets(q)
    with patch.object(W.QMessageBox,"question",return_value=W.QMessageBox.Discard):
        assert t.close() and not store.path.exists()
    assert host.close()
    return dict(private_test_exit=67,table_rows=2,immediate_click_copy=True,
          unfinished_text_restored=True,full_si_precision=expected,model_change_blocked=True,
          changed_source_protected=True,live_session_lock=True,cancel_preserved=True,
          saved_copy_clears=True,undo_clears=True,discard_clears=True,corrupt_copy_ignored=True)


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--child",type=Path)
    p.add_argument("--report",type=Path)
    args=p.parse_args()
    if args.child:
        raise SystemExit(child(args.child))
    with TemporaryDirectory(prefix="ArmStudio 路点意外退出 ") as tmp:
        result=exercise(Path(tmp))
        out=json.dumps(result,indent=2)
        if args.report:
            args.report.write_text(out+"\n","utf8")
        print(out)
