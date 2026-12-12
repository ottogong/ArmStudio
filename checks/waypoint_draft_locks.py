"""Windows 原生窗口关闭、换工程和第三方进程的路点草稿锁。"""
import argparse
import ctypes
from ctypes.wintypes import DWORD
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import traceback
from unittest.mock import patch

HERE=Path(__file__).resolve()
ROOT=HERE.parents[1]
sys.path[:0]=[str(ROOT),str(HERE.parent)]


def try_locks(files):
    from PySide6.QtCore import QCoreApplication, QLockFile
    app=QCoreApplication([])
    answer=[]
    for f in files:
        lock=QLockFile(str(f)+".lock")
        lock.setStaleLockTime(0)
        acquired=lock.tryLock(0)
        pid=None if acquired else lock.getLockInfo()[0]
        if acquired:
            lock.unlock()
        answer.append(dict(claimed=acquired,owner_pid=pid,draft_exists=f.exists()))
    return answer


def exercise(work):
    from PySide6 import QtCore as C, QtWidgets as W
    from studio.project import Project
    from studio.ui import MainWindow
    from studio.workbench_waypoints import WaypointWindow
    app=W.QApplication([])
    app.setQuitOnLastWindowClosed(False)
    first=Project.open(ROOT/"examples/V2_J1_J2").save_as(work/"桌面一")
    second=first.save_as(work/"桌面二")
    violations=[]
    cases={}
    close_events=[]
    real_close=WaypointWindow.closeEvent

    def observed_close(table,event):
        close_events.append(table.drafts.store.path)
        return real_close(table,event)

    def claim(*tables):
        files=[t.drafts.store.path for t in tables]
        cmd=[Path(sys.executable).with_name("python.exe"),"-B","-X","utf8",HERE,"--claim",*files]
        reply=subprocess.run(cmd,cwd=work,capture_output=True,creationflags=subprocess.CREATE_NO_WINDOW,timeout=15)
        assert reply.returncode==0,reply.stderr.decode("utf8","replace")
        return json.loads(reply.stdout)

    def draft(expanded=False):
        host=MainWindow(first)
        host.show()
        host.physics_timer.stop()
        host.display_timer.stop()
        t=host.show_tool("waypoints",draft=True)
        t.append_targets(dict(t.start_pose))
        if expanded:
            host.show_tool("waypoints")
            t.fold()
        assert t.dirty and t.retained and t.isHidden()
        return host,t

    def result(name,observed,expected,**extra):
        cases[name]=dict(observed=observed,expected=expected,**extra)
        if observed!=expected:
            violations.append(name)

    with patch.object(WaypointWindow,"closeEvent",observed_close):
        # Preserve the actual interaction that exposed this Qt state on Windows: docked
        # gamepad, several 3D drags, a project change and a never-expanded second table.
        from waypoint_strip import exercise as exercise_strip
        strip_work=work/"原生视口完整操作"
        strip_work.mkdir()
        appended=[]
        real_append=WaypointWindow.append_targets
        def note_append(table,*args,**kwargs):
            count=real_append(table,*args,**kwargs)
            appended.append(table)
            return count
        with patch.object(WaypointWindow,"append_targets",note_append):
            strip_result=exercise_strip(strip_work,None)
        last=appended[-1]
        path=last.drafts.store.path
        after=claim(last)[0]
        result("close_after_viewport_project_change",
               dict(released=after["claimed"],draft_removed=not path.exists(),retained=last.retained),
               dict(released=True,draft_removed=True,retained=False),
               foreign_probe=after,qt_close_events=close_events.count(path),
               prior_fold_reopen_cycles=strip_result["fold_reopen_cycles"])
        keeper,other=draft()
        for expanded in (False,True):
            for change in ("cancel_close","discard_switch"):
                host,table=draft(expanded)
                path=table.drafts.store.path
                key=("folded_after_expanding" if expanded else "never_expanded")+"_"+change
                # Keep the GUI and its Python objects alive while another process tests both locks.
                held=claim(table,other)
                assert all(not s["claimed"] and s["owner_pid"]==os.getpid() for s in held)
                assert not other.drafts.restore(path)
                old=path.read_bytes()
                created=table.testAttribute(C.Qt.WA_WState_Created)
                event_count=close_events.count(path)
                choice=W.QMessageBox.Cancel if change=="cancel_close" else W.QMessageBox.Discard
                with patch.object(W.QMessageBox,"question",return_value=choice) as question:
                    accepted=host.close() if change=="cancel_close" else host.open_project(second.root)
                now,peer=claim(table,other)
                cancelled=change=="cancel_close"
                result(key,dict(accepted=bool(accepted),questions=question.call_count,
                                retained=table.retained,other_lock_held=not peer["claimed"],
                                draft_unchanged=path.exists() and path.read_bytes()==old,
                                external_can_claim=now["claimed"],still_on_first=host.project.root==first.root),
                       dict(accepted=not cancelled,questions=1,retained=cancelled,other_lock_held=True,
                            draft_unchanged=cancelled,external_can_claim=not cancelled,still_on_first=cancelled),
                       window_was_created=created,qt_close_events=close_events.count(path)-event_count,
                       external_lock_before=held[0],external_lock_after=now)
                # The original test's temporary tree lives in the parent process.
                # Any pre-fix leaked lock survives inspection here until this isolated GUI exits.
                if host.isVisible():
                    with patch.object(W.QMessageBox,"question",return_value=W.QMessageBox.Discard):
                        host.close()
        path=other.drafts.store.path
        with patch.object(W.QMessageBox,"question",return_value=W.QMessageBox.Save), \
             patch.object(W.QFileDialog,"getSaveFileName",return_value=("","")) as choose:
            accepted=other.close()
        after=claim(other)[0]
        result("cancel_save_dialog",dict(closed=accepted,choose_calls=choose.call_count,held=not after["claimed"]),
               dict(closed=False,choose_calls=1,held=True))
        dst=first.root/"motions"/"已选保存.waypoints.json"
        with patch.object(W.QMessageBox,"question",return_value=W.QMessageBox.Save), \
             patch.object(W.QFileDialog,"getSaveFileName",return_value=(str(dst),"")):
            accepted=other.close()
        after=claim(other)[0]
        result("save_hidden",dict(closed=accepted,saved=dst.is_file(),released=after["claimed"],
                                 draft_removed=not path.exists()),dict(closed=True,saved=True,released=True,draft_removed=True))
        with patch.object(W.QMessageBox,"question",return_value=W.QMessageBox.Discard):
            keeper.close()
    recovery=None
    if not violations:
        from waypoint_recovery import exercise as recover_after_crash
        fresh=work/"意外退出"
        fresh.mkdir()
        recovery=recover_after_crash(fresh)
    return dict(platform=app.platformName(),private_desktop=True,pid=os.getpid(),
                waypoint_window_sha256=sha256((ROOT/"studio/workbench_waypoints.py").read_bytes()).hexdigest(),
                cases=cases,violations=violations,crash_recovery=recovery)


def native(folder):
    from portable_gui_launcher import PrivateDesktop
    with PrivateDesktop() as desk:
        env=dict(os.environ,QT_QPA_PLATFORM="windows",QT_SCALE_FACTOR="1.5",
                 ARMSTUDIO_SETTINGS_DIR=str(folder/"设置"))
        desk.start(Path(sys.executable).with_name("pythonw.exe"),["-B","-X","utf8",HERE,"--worker",folder],folder,env)
        assert desk.kernel.WaitForSingleObject(desk.proc,95000)==0,"原生路点窗口验收超时"
        rc=DWORD()
        desk.kernel.GetExitCodeProcess(desk.proc,ctypes.byref(rc))
        err=folder/"error.txt"
        assert rc.value==0,err.read_text("utf8") if err.is_file() else rc.value
        return json.loads((folder/"result.json").read_bytes())


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--claim",type=Path,nargs="+",help=argparse.SUPPRESS)
    parser.add_argument("--worker",type=Path,help=argparse.SUPPRESS)
    parser.add_argument("--report",type=Path)
    args=parser.parse_args()
    if args.claim:
        print(json.dumps(try_locks(args.claim)))
    elif args.worker:
        try:
            (args.worker/"result.json").write_text(json.dumps(exercise(args.worker)),"utf8")
        except BaseException:
            (args.worker/"error.txt").write_text(traceback.format_exc(),"utf8")
            raise
    else:
        with TemporaryDirectory(prefix="路点锁 原生 ") as tmp:
            results=native(Path(tmp))
        output=json.dumps(results,ensure_ascii=False,indent=2)+"\n"
        if args.report:
            args.report.write_text(output,encoding="utf8")
        print(output,end="")
        raise SystemExit(1 if results["violations"] else 0)
