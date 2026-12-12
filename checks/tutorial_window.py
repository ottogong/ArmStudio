"""搬动中文安装目录、锁定 Windows ACL，走正常菜单与新建实验入口。"""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]


def check_ui(install,user,shot):
    sys.path.insert(0,str(install))
    from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
    from PySide6.QtTest import QTest
    from studio.project import Project
    from studio.ui import MainWindow
    from studio import workbench_tutorials as module

    assert Path(module.__file__).resolve()==install/"studio/workbench_tutorials.py"
    assert not Path.cwd().is_relative_to(install)
    app=W.QApplication([])
    app.setQuitOnLastWindowClosed(False)
    if app.platformName()=="offscreen":
        for name in ("msyh.ttc","msyhbd.ttc","segoeui.ttf"):
            G.QFontDatabase.addApplicationFont(str(Path(os.environ["WINDIR"])/"Fonts"/name))
        app.setFont(G.QFont("Microsoft YaHei UI",10))
    host=MainWindow(Project.open(install/"examples"/"V2_J1_J2").save_as(user/"我的工程"))
    host.resize(810,510)
    host.show()
    host.physics_timer.stop()
    host.display_timer.stop()
    left=C.Qt.MouseButton.LeftButton
    def wait(condition):
        end=monotonic()+5
        while not condition():
            app.processEvents()
            sleep(.015)
            assert monotonic()<end
    def click(control):
        assert control.isVisible() and control.isEnabled(),control.objectName()
        QTest.mouseClick(control,left)
        app.processEvents()

    try:
        action=host.findChild(G.QAction,"action_tutorials")
        menu=next(o for o in action.associatedObjects() if isinstance(o,W.QMenu))
        assert "帮助" in menu.title()
        menu.popup(host.menuBar().mapToGlobal(host.menuBar().actionGeometry(menu.menuAction()).bottomLeft()))
        QTest.mouseClick(menu,left,pos=menu.actionGeometry(action).center())
        wait(lambda:"tutorials" in host.workbenches)
        win=host.workbenches["tutorials"]
        assert win.folder==install/"assets/tutorials"
        assert win.isVisible() and not win.image.frame.isNull()
        before={p.name:sha256(p.read_bytes()).hexdigest() for p in win.folder.iterdir() if p.is_file()}
        pose=host.session.pose()
        win.resize(415,315)
        QTest.qWait(60)
        assert win.width()<=419 and win.height()<=320,(win.size(),win.minimumSizeHint())
        for w in (win.play,win.seek,win.external,win.folder_button):
            assert win.rect().contains(C.QRect(w.mapTo(win,C.QPoint()),w.size())),w.objectName()
        calls=[]
        def no_player(url):
            assert url.isLocalFile()
            calls.append(Path(url.toLocalFile()).resolve())
            return False
        decoded=[]
        with patch.object(G.QDesktopServices,"openUrl",side_effect=no_player):
            assert all(win.pick.findData(key)>=0 for key in ("v2-cspace","v2-compare","v2-tangent","v2-recovery"))
            for index in range(win.pick.count()):
                win.pick.setCurrentIndex(index)
                assert win.reader is None and win.index==0
                click(win.play)
                wait(lambda:win.index>=6)
                click(win.play)
                observed=win.index
                QTest.qWait(200)
                assert win.index==observed and not win.timer.isActive()
                # End/Home are ordinary keyboard seek commands, and selecting the end frame
                # decodes embedded subtitles from the actual source even without a system player.
                win.seek.setFocus()
                QTest.keyClick(win.seek,C.Qt.Key_End)
                assert win.index==win.frames-1 and win.reader.index==win.frames and win.caption.text()
                last=win.image.frame.toImage()
                click(win.play)
                wait(lambda:4<=win.index<20)
                assert win.image.frame.toImage()!=last
                click(win.play)
                decoded.append(dict(file=win.file.name,count=win.frames,caption=win.caption.text()))
            assert not calls
            click(win.external)
            assert calls==[win.file.resolve()]
            assert win.path.isVisible() and win.path.isReadOnly() and win.path.text()==str(win.file)
            assert win.path.selectedText()==win.path.text() and "系统未能" in win.notice.text()
            click(win.folder_button)
            assert calls[-1]==win.folder.resolve() and len(calls)==2
            click(win.play)
            wait(lambda:win.index>8)
            assert not win.notice.isVisible() and not win.path.isVisible()
            win.showMinimized()
            wait(lambda:not win.timer.isActive())
            action.trigger()
            wait(lambda:win.isVisible() and not win.isMinimized())
            QTest.qWaitForWindowExposed(win)
            QTest.qWait(80)
            win.seek.setValue(100)
            if shot:
                win.resize(610,440)
                QTest.qWait(55)
                assert win.grab().save(str(shot))
            click(win.play)
            assert win.timer.isActive(),(win.isVisible(),win.isMinimized(),host.isMinimized(),
                                         win.play.text(),win.notice.text(),win.index,win.frames)
            QTest.keyClick(win,C.Qt.Key_Escape)
            wait(lambda:not win.isVisible())
            assert win.reader is None and not win.timer.isActive()
            # Opening from the V2 start card must preserve the filled-in experiment form.
            host.findChild(G.QAction,"action_new_experiment").trigger()
            gallery=host._example_library
            wait(lambda:gallery.isVisible())
            assert gallery.personal and gallery.entry["id"]=="v2_j1_j2"
            gallery.project_name.setText("未创建的试车计划")
            click(gallery.movies)
            following=host.workbenches["tutorials"]
            assert following.isVisible() and gallery.project_name.text()=="未创建的试车计划"
            with patch("studio.vision_source.Input",side_effect=OSError("测试夹具：视频解码器不可用")):
                click(following.play)
            assert "内嵌播放不可用" in following.notice.text() and following.external.isEnabled()
            assert following.path.text()==str(following.file)
            following.close()
            gallery.close()
        host.activateWindow()
        QTest.qWait(65)
        QTest.keyClick(host,C.Qt.Key_K,C.Qt.ControlModifier)
        wait(lambda:host.workspace.finder is not None)
        finder=host.workspace.finder
        finder.query.setText("短片")
        assert finder.results.topLevelItemCount()==1
        assert finder.results.topLevelItem(0).data(0,C.Qt.ItemDataRole.UserRole) is action
        QTest.keyClick(finder.query,C.Qt.Key_Return)
        wait(lambda:host.workbenches["tutorials"].isVisible())
        assert host.session.pose()==pose and host.session.clock==0
        assert before=={p.name:sha256(p.read_bytes()).hexdigest() for p in (install/"assets/tutorials").iterdir() if p.is_file()}
        return dict(qt=app.platformName(),scale=host.devicePixelRatioF(),minimum_tested=[415,315],
                    resources_moved=True,installed_source=True,windows_deny_write_acl=True,
                    read_only_originals_unchanged=True,decoded=decoded,menu_and_v2_start=True,ctrl_k_search=True,
                    system_player_needed=False,refused_system_file_and_folder_dispatch=True,
                    copyable_original_path=True,decoder_failure_fallback=True,
                    minimized_paused=True,escape_released_file=True,unsaved_name_preserved=True,
                    simulation_and_project_selection_unchanged=True)
    finally:
        host.close()


def suite(work,shot,platform):
    from portable_cad import readonly_install
    work=work.resolve()
    initial=work/"首次解压"
    moved=work/"搬家后 · 只读"/"ArmStudio"
    user=work/"用户文件"
    user.mkdir()
    for sub in ("studio","assets/tutorials","assets/examples","examples/bench","examples/V2_J1_J2"):
        shutil.copytree(ROOT/sub,initial/sub,ignore=shutil.ignore_patterns("__pycache__","*.pyc","runs"))
    (initial/"runtime").mkdir()
    moved.parent.mkdir()
    assert initial.resolve().is_relative_to(work) and moved.resolve().is_relative_to(work)
    initial.rename(moved)
    assert not initial.exists()
    output=user/"report.json"
    env=dict(os.environ,PYTHONDONTWRITEBYTECODE="1",ARMSTUDIO_SETTINGS_DIR=str(user/"独立设置"),
             QT_QPA_PLATFORM=platform,QT_SCALE_FACTOR="1.5")
    args=["-B","-X","utf8",str(Path(__file__).resolve()),"--worker",str(moved),str(user),
          "--report",str(output)]
    if shot:
        args+=["--image",str(shot)]
    with readonly_install(moved,template=moved/"assets/tutorials/v2-waypoints.mp4"):
        if platform=="windows":
            import ctypes as ct
            from ctypes import wintypes
            from portable_gui_launcher import PrivateDesktop
            with PrivateDesktop() as desktop:
                desktop.start(sys.executable,args,str(user),env)
                assert desktop.kernel.WaitForSingleObject(desktop.proc,45000)==0
                code=wintypes.DWORD()
                desktop.kernel.GetExitCodeProcess(desktop.proc,ct.byref(code))
                desktop.kernel.CloseHandle(desktop.proc)
                desktop.proc=None
                assert code.value==0,(user/"error.txt").read_text("utf8") if (user/"error.txt").exists() else code.value
        else:
            subprocess.run([sys.executable,*args],cwd=user,env=env,check=True,timeout=50)
    return json.loads(output.read_bytes())


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker",nargs=2,type=Path)
    parser.add_argument("--platform",choices=("offscreen","windows"),default="offscreen")
    parser.add_argument("--report",type=Path)
    parser.add_argument("--image",type=Path)
    args=parser.parse_args()
    if args.worker:
        try:
            result=check_ui(*args.worker,args.image)
        except Exception:
            import traceback
            (args.worker[1]/"error.txt").write_text(traceback.format_exc(),"utf8")
            raise
    else:
        if os.name!="nt":
            raise SystemExit("本项检查依赖 Windows 用户 ACL。")
        with TemporaryDirectory() as tmp:
            result=suite(Path(tmp),args.image.resolve() if args.image else None,args.platform)
    if args.report:
        args.report.write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n","utf8")
    if not args.worker:
        print(json.dumps(result,ensure_ascii=True))
