"""从真实构型窗口保存离线双图，核对当前游标、两路原始采样与模态期间的现场。"""
import argparse
import ctypes
from ctypes.wintypes import DWORD
import json
from math import degrees, radians
import os
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
import traceback

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))


def payload(path):
    text=path.read_text("utf8")
    match=re.search(r'<script\b[^>]*\bid="payload"[^>]*>(.*?)</script>',text,re.S)
    assert match
    return json.loads(match.group(1))


def exercise(root,image):
    from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
    from PySide6.QtTest import QTest
    from checks.desktop import await_condition
    from studio.example_workspace import copy_template
    from studio.scene import make_object
    from studio.ui import MainWindow
    W.QApplication.setAttribute(C.Qt.AA_DontUseNativeDialogs)
    app=W.QApplication([])
    app.setQuitOnLastWindowClosed(False)
    errors=[]
    sys.excepthook=lambda *args:errors.append("".join(traceback.format_exception(*args)))
    def with_post(project):
        post=make_object("对照立柱","obstacle")
        post.update(pos=[.2954423259,.1460944533,.12],size=[.008,.008,.08])
        project.data["scene"].append(post)
    project=copy_template(ROOT/"examples/V2_J1_J2",root/"裸臂与障碍",prepare=with_post)
    host=MainWindow(project)
    host.showMaximized()
    host.workspace.select("observe")
    host.physics_timer.stop()
    menu_uses=[]
    try:
        action=host.findChild(G.QAction,"action_configuration_space")
        action.trigger()
        d=host.configuration_dock
        pair=d.comparison
        assert d.isVisible() and not d.plot_action.isEnabled()
        state=lambda:(host.session.clock,host.session.status,host.session.command_timestamp,
                      *(getattr(host.session.engine.data,k).tobytes() for k in ("qpos","qvel","ctrl")))
        initial=state()
        def export(path,during=None):
            menu=d.exports.menu()
            route=d.line
            at_action=[]
            selected=[]
            def choose_action():
                try:
                    menu.setActiveAction(d.plot_action)
                    if image and not menu_uses:
                        # The popup has its own HWND. Place its real pixels at its actual coordinates.
                        shot=host.grab()
                        painter=G.QPainter(shot)
                        painter.drawPixmap(host.mapFromGlobal(menu.mapToGlobal(C.QPoint())),menu.grab())
                        painter.end()
                        assert shot.save(str(image))
                    menu_uses.append(menu.activeAction().text())
                    at_action.append(d.slider.value())
                    QTest.keyClick(menu,C.Qt.Key_Return)
                except BaseException:
                    errors.append(traceback.format_exc())
                    menu.close()
            def popup():
                C.QTimer.singleShot(20,menu,choose_action)
            def handle_dialog():
                dlg=app.activeModalWidget()
                if not isinstance(dlg,W.QFileDialog):
                    return
                clock.stop()
                try:
                    assert d.play_started is None and d.line is route and d.slider.value()==at_action[0]
                    if during:
                        during()
                    selected.append(dlg.windowTitle())
                    if path is None:
                        dlg.reject()
                    else:
                        dlg.setDirectory(str(path.parent))
                        dlg.findChild(W.QLineEdit,"fileNameEdit").setText(path.name)
                        dlg.accept()
                except BaseException:
                    errors.append(traceback.format_exc())
                    dlg.reject()
            clock=C.QTimer(interval=30)
            clock.timeout.connect(handle_dialog)
            menu.aboutToShow.connect(popup)
            clock.start()
            d.scroll.ensureWidgetVisible(d.exports)
            d.window().activateWindow()
            d.exports.setFocus()
            QTest.qWait(35)
            QTest.keyClick(d.exports,C.Qt.Key_Space)
            await_condition(lambda:selected or errors,"键盘未打开导出菜单及文件选择器")
            menu.aboutToShow.disconnect(popup)
            clock.stop()
            assert selected==["保存离线双图为新文件"] and not errors,(selected,errors)
            assert state()==initial
            return at_action[0]
        def compare(poses):
            d.show_segments(d.snapshot(),[(radians(a),radians(b)) for a,b in poses],"测试选段")
            pair.start_action.trigger()
            await_condition(lambda:pair.result is not None and pair.future is None,"两路线未完成")
            return pair.result
        def check_rows(data,result):
            for path,kind in zip(data["routes"],("joint","cartesian"),strict=True):
                original=result[kind]
                assert path["samples"]==[[s["u"], *map(degrees,s["q"]),
                                        *(1000*v for v in s["xyz"]),s["blocked"]] for s in original["samples"]]
                assert path["reason"]==(original.get("failure") or {}).get("message","")

        d.demo.click()
        d.slider.setValue(17)
        saved_line=d.line
        single=root/"单条路线.html"
        d.play()
        single_index=export(single)
        resumed=d.play_started is not None
        d.pause()
        assert resumed and d.slider.value()==single_index and d.line is saved_line
        assert single.is_file(),(host.statusBar().currentMessage(),list(root.glob("*.html")),list(project.root.glob("*.html")))
        one=payload(single)
        rows=one["routes"][0]["samples"]
        assert one["index"]==single_index and len(rows)==len(saved_line)==81
        assert rows==[[i/80,*map(degrees,r["q"]),*(1000*v for v in r["xyz"]),r["blocked"]]
                      for i,r in enumerate(saved_line)]
        export(None)
        assert d.line is saved_line and d.slider.value()==single_index
        late=root/"期间被占用.html"
        export(late,lambda:late.write_bytes(b"other publisher"))
        assert late.read_bytes()==b"other publisher" and "未保存" in host.statusBar().currentMessage()

        full=compare([(-35,80),(55,80)])
        d.slider.setValue(40)
        pair.swap_action.trigger()
        assert pair.selected=="cartesian" and d.slider.value()==40
        both=root/"两种路线.html"
        export(both)
        data=payload(both)
        check_rows(data,full)
        assert data["index"]==40 and pair.selected=="cartesian" and d.slider.value()==40
        partial=compare([(1,95),(-51,150),(117,150)])
        small=len(partial["cartesian"]["samples"])
        assert 1<small<81 and partial["cartesian"]["failure"]
        d.slider.setValue(80)
        failed=root/"失败路段.html"
        export(failed)
        short=payload(failed)
        check_rows(short,partial)
        assert short["index"]==80 and short["routes"][1]["samples"][-1][0]<1
        pair.swap_action.trigger()
        assert pair.selected=="cartesian" and d.slider.value()==small-1
        snapshot=root/"原来所选轨迹.html"
        export(snapshot,lambda:d.example(axis=1))
        frozen=payload(snapshot)
        check_rows(frozen,partial)
        assert frozen["index"]==small-1 and d.label=="固定第一轴"
        assert pair.result is None and d.plot_action.isEnabled()
        d.clear_line()
        assert not d.plot_action.isEnabled() and state()==initial
        return dict(qt=app.platformName(),scale=host.devicePixelRatioF(),menu_exports=len(menu_uses),
                    single=dict(count=len(rows),cursor=one["index"],modal_paused_and_resumed=resumed),
                    pair=dict(counts=[len(r["samples"]) for r in data["routes"]],cursor=40,
                              blocked=[sum(s[-1] for s in r["samples"]) for r in data["routes"]]),
                    partial=dict(count=small,last_u=short["routes"][1]["samples"][-1][0],reason=short["routes"][1]["reason"],
                                 cursor_beyond_failure=short["index"],partial_route_cursor=frozen["index"]),
                    original_preview_exported_after_modal_route_change=True,no_overwrite=True,cancel_preserved_preview=True,
                    exact_per_sample_values=True,simulation_clock_commands_and_state_unchanged=True)
    finally:
        host.close()


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--report",type=Path)
    p.add_argument("--image",type=Path)
    p.add_argument("--worker",type=Path,help=argparse.SUPPRESS)
    opts=p.parse_args()
    if opts.worker:
        try:
            result=exercise(opts.worker,opts.image)
            (opts.worker/"ready.json").write_text(json.dumps(result),"utf8")
        except BaseException:
            (opts.worker/"error.txt").write_text(traceback.format_exc(),"utf8")
            raise
    else:
        from portable_gui_launcher import PrivateDesktop
        with TemporaryDirectory(prefix="双图 原生检查 ") as temp, PrivateDesktop() as desk:
            folder=Path(temp)
            env=dict(os.environ,ARMSTUDIO_SETTINGS_DIR=str(folder/"设置"),QT_QPA_PLATFORM="windows",
                     QT_SCALE_FACTOR=os.getenv("QT_SCALE_FACTOR","1.5"))
            args=["-B","-X","utf8",Path(__file__).resolve(),"--worker",folder]
            if opts.image:
                args.extend(["--image",opts.image.resolve()])
            desk.start(Path(sys.executable).with_name("pythonw.exe"),args,folder,env)
            assert desk.kernel.WaitForSingleObject(desk.proc,45000)==0,"双图原生操作超时"
            code=DWORD()
            desk.kernel.GetExitCodeProcess(desk.proc,ctypes.byref(code))
            error=folder/"error.txt"
            assert not error.exists() and code.value==0,error.read_text("utf8") if error.exists() else code.value
            result=json.loads((folder/"ready.json").read_bytes())
        if opts.report:
            opts.report.write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n","utf8")
        print(json.dumps(result,ensure_ascii=True))
