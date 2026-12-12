"""在 Windows 帮助菜单取当前工程的命令，交给真正的 PowerShell，无需切换目录。"""
import argparse
from ast import literal_eval
from base64 import b64encode
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch


ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))


def python_samples(win, host, project, checkpoint, cwd, caller, app):
    from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
    from PySide6.QtTest import QTest
    from studio.checkpoint import capture
    from studio.headless import advance_steps, freeze, open_project, snapshot

    def files():
        return {path.relative_to(project.root): sha256(path.read_bytes()).hexdigest()
                for path in project.root.rglob("*") if path.is_file()}

    before = files()
    saved = checkpoint.read_bytes()
    host.session.start()
    live = capture(host.session)
    result = []
    try:
        win.mode.setCurrentIndex(win.mode.findData("python"))
        app.processEvents()
        assert win.path.isReadOnly() and win.field.isReadOnly()
        assert win.python_options.isVisible() and not win.record.isVisible()
        for steps, source, probe in [(5, None, False), (100, checkpoint, True)]:
            if source is None:
                win.clear_checkpoint()
            else:
                with patch.object(W.QFileDialog, "getOpenFileName", return_value=(str(source), "")):
                    QTest.mouseClick(win.origin,C.Qt.LeftButton)
                assert "所选现场" in win.note.text()
            win.steps.setCurrentIndex(win.steps.findData(steps))
            win.probe.setChecked(probe)
            assert win.copy.text() == "复制 Python 代码" and "Python" in win.field.accessibleName()
            clipboard = []
            with patch.object(G.QClipboard, "setText", lambda _, text: clipboard.append(text)):
                QTest.mouseClick(win.copy,C.Qt.LeftButton)
            assert clipboard == [win.field.toPlainText()] and win.copy.text() == "已复制 Python 代码"
            code = clipboard[0]
            # Code arrives byte-for-byte on stdin. -I -S isolates the caller even from its own site packages.
            bootstrap = ("import sys, importlib.util\n"
                         "assert sys.flags.isolated and sys.flags.no_site\n"
                         "assert all(importlib.util.find_spec(n) is None for n in ('PySide6','numpy','mujoco'))\n"
                         "exec(compile(sys.stdin.buffer.read(), '<copied Python>', 'exec'))")
            ran = subprocess.run([str(caller),"-I","-S","-B","-X","utf8","-c",bootstrap],
                                 cwd=cwd,input=code.encode("utf8"),capture_output=True,timeout=35,
                                 creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
            assert ran.returncode == 0, (str(caller),ran.returncode,
                                         ran.stdout.decode("utf8","replace"),ran.stderr.decode("utf8","replace"))
            with open_project(project.root, checkpoint=source) as reference:
                start = reference.clock
                advance_steps(reference, steps)
                expected = snapshot(reference)
                readings = ran.stdout.decode("utf8").splitlines()
                assert len(readings) == (5 if probe else 4), readings
                def reading(i, title):
                    assert readings[i].startswith(title+" "), readings[i]
                    return literal_eval(readings[i][len(title)+1:])
                assert reading(0, "起始时刻 (s)") == start
                assert reading(1, "步进后时刻 (s)") == expected["time_s"]
                assert reading(2, "反馈角 (rad)") == expected["joints_rad"]
                assert reading(3, "端面世界坐标 (m)") == expected["tip_world_m"]
                blocked = None
                if probe:
                    blocked = freeze(reference).point(expected["joints_rad"])["blocked"]
                    assert reading(4, "当前构型受阻") is blocked
                result.append(dict(steps=steps, from_checkpoint=bool(source), start_s=start,
                                   **expected, blocked=blocked))
        assert host.session.status=="running" and capture(host.session)==live
        assert checkpoint.read_bytes()==saved and files()==before and not list(cwd.iterdir())
        return dict(runs=result, service_from_installed_runtime=(ROOT/"runtime/pythonw.exe")==Path(sys.executable),
                    caller_isolated_without_site_or_simulation_packages=True,
                    read_only_fields=True, running_desktop_retained=True,
                    project_and_checkpoint_bytes_unchanged=True, caller_cwd_empty=True)
    finally:
        host.session.pause()


def check(folder,image,caller):
    from PySide6 import QtCore as C,QtGui as G,QtWidgets as W
    from PySide6.QtTest import QTest
    from studio.headless import advance_steps,save_checkpoint
    from studio.project import Project
    from studio.ui import MainWindow
    os.environ["ARMSTUDIO_SETTINGS_DIR"]=str(folder/"独立用户")
    app=W.QApplication.instance() or W.QApplication([])
    p=Project.open(ROOT/"examples/V2_J1_J2").save_as(folder/"我的 'J1' & 小臂’s 夹块")
    demo="scripts/暂停‘测试’.py"
    (p.root/demo).write_text("print('RUN_FROM_MY_PROJECT')\narm.wait(.012)\n",'utf8')
    p.data['scripts'].append(demo)
    p.save()
    original=(p.root/"project.json").read_bytes()
    host=MainWindow(p)
    host.show()
    host.physics_timer.stop()
    host.display_timer.stop()
    cwd=folder/"其他起始目录"
    cwd.mkdir()
    powershell=Path(os.environ["SystemRoot"])/"System32/WindowsPowerShell/v1.0/powershell.exe"
    def run(cmd):
        code="[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)\n"+cmd+"\nif (-not $?) { exit 1 }"
        result=subprocess.run([str(powershell),"-NoProfile","-NonInteractive","-EncodedCommand",
                     b64encode(code.encode('utf-16le')).decode()],cwd=cwd,
                     env=dict(os.environ,QT_QPA_PLATFORM="forbidden",DISPLAY=""),
                     stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=45)
        assert result.returncode==0,(cmd,result.stdout,result.stderr)
        return result.stdout.decode('utf-8-sig')
    try:
        act=host.findChild(G.QAction,"action_headless_commands")
        menu=next(o for o in act.associatedObjects() if isinstance(o,W.QMenu))
        assert "帮助" in menu.title()
        menu.popup(host.menuBar().mapToGlobal(host.menuBar().actionGeometry(menu.menuAction()).bottomLeft()))
        QTest.qWait(30)
        QTest.mouseClick(menu,C.Qt.LeftButton,pos=menu.actionGeometry(act).center())
        win=host.workbenches["headless_commands"]
        assert win.isVisible() and win.path.text()==str(p.root/"project.json")
        def choose(key):
            win.mode.setCurrentIndex(win.mode.findData(key))
            app.processEvents()
            return win.field.toPlainText()
        copied=[]
        with patch.object(G.QClipboard,"setText",lambda _,v:copied.append(v)):
            QTest.mouseClick(win.copy,C.Qt.LeftButton)
        assert copied==[win.field.toPlainText()] and win.copy.text()=="已复制"
        first=json.loads(run(choose("example")))
        assert first["executed_steps"]==100
        compared=json.loads(run(choose("compare")))
        assert len(compared["joint"]["samples"])==81
        host.session.set_target("J1",.9)
        advance_steps(host.session,100)
        state=host.session.joints()["J1"]["value"]
        cp=folder/"保存时的 '肩轴' ‘姿态’.armstate"
        save_checkpoint(host.session,cp)
        with patch.object(W.QFileDialog,"getOpenFileName",return_value=(str(cp),"")):
            QTest.mouseClick(win.origin,C.Qt.LeftButton)
        repeated=json.loads(run(win.field.toPlainText()))
        assert "所选现场" in win.note.text() and "工程初始姿态" not in win.note.text()
        assert abs(repeated["start"][0]-state)<1e-12 and repeated["start"]!=compared["start"]
        tangent=json.loads(run(choose("local")))
        assert "所选现场" in win.note.text() and abs(tangent["q_rad"][0]-state)<1e-12
        assert set(tangent["tangent_mm_per_deg"])=={"J1","J2"} and abs(tangent["snapshot_time_s"]-.2)<1e-10
        external=python_samples(win,host,p,cp,cwd,caller,app)
        choose("compare")
        assert win.copy.text()=="复制命令" and not win.python_options.isVisible()
        if image:
            app.processEvents()
            assert win.grab().save(str(image))
        QTest.mouseClick(win.clear_btn,C.Qt.LeftButton)
        assert win.checkpoint is None
        choose("script")
        win.script.setCurrentIndex(win.script.findData(demo))
        assert "RUN_FROM_MY_PROJECT" in run(win.field.toPlainText())
        QTest.mouseClick(win.record,C.Qt.LeftButton,pos=C.QPoint(8,win.record.height()//2))
        assert win.record.isChecked() and "--record" in win.field.toPlainText()
        recorded=run(win.field.toPlainText())
        assert "RUN_FROM_MY_PROJECT" in recorded and "RUN_RECORD=" in recorded,recorded[-1400:]
        interactive=json.loads(run(choose("client")))
        assert interactive["within_tolerance"] and interactive["steps"]>0
        assert host.session.joints()["J1"]["value"]==state and abs(host.session.clock-.2)<1e-10
        assert (p.root/"project.json").read_bytes()==original and not list(cwd.iterdir())
        other=Project.open(ROOT/"examples/bench").save_as(folder/"另一台架")
        assert host.open_project(other.root)
        act.trigger()
        current=host.workbenches["headless_commands"]
        assert current is not win and current.path.text()==str(other.root/"project.json")
        assert not any(str(p.root) in s for s in (current.path.text(),current.field.toPlainText()))
        return dict(platform=app.platformName(),shell=str(powershell),terminal_cwd_unchanged=True,
                    selected_project_manifest_unchanged=True,clipboard_mock_to_preserve_user_contents=True,
                    example_steps=100,comparison_points_each=81,replayed_checkpoint_j1_rad=state,
                    checkpoint_tangent=tangent["tangent_mm_per_deg"],
                    script_and_record=True,powershell_control_feedback=interactive,
                    external_python=external,
                    switching_projects_retargets_dialog=True,quoted_paths="中文 空格 & 直引号 弯引号")
    finally:
        host.close()


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report",type=Path)
    parser.add_argument("--image",type=Path)
    parser.add_argument("--private",action="store_true",help="在专用 Windows 桌面运行，复制动作写入测试替身")
    parser.add_argument("--app",type=Path,help="测试已解压且包含客户端的完整版；默认使用本源码和虚拟环境")
    parser.add_argument("--caller",type=Path,default=Path(sys._base_executable),help="用于 -I -S 测试的普通 Python 解释器")
    parser.add_argument("--worker",type=Path,help=argparse.SUPPRESS)
    args=parser.parse_args()
    if args.app:
        ROOT=args.app.resolve(strict=True)
        sys.path.insert(0,str(ROOT))
    if args.worker:
        import traceback
        try:
            data=check(args.worker,args.image,args.caller)
            (args.worker/"result.json").write_text(json.dumps(data),"utf8")
        except BaseException:
            (args.worker/"error.txt").write_text(traceback.format_exc(),"utf8")
            raise
        sys.exit(0)
    with TemporaryDirectory(prefix="终端命令验收 ") as work:
        folder=Path(work)
        if args.private:
            import ctypes
            from ctypes.wintypes import DWORD
            from portable_gui_launcher import PrivateDesktop
            with PrivateDesktop() as desk:
                python=ROOT/"runtime/pythonw.exe" if args.app else Path(sys.executable).with_name("pythonw.exe")
                flags=["-B","-X","utf8",Path(__file__).resolve(),"--worker",folder,
                       "--app",ROOT,"--caller",args.caller.resolve()]
                if args.image:
                    flags.extend(("--image",args.image.resolve()))
                desk.start(python,flags,folder,dict(os.environ,QT_QPA_PLATFORM="windows"))
                assert desk.kernel.WaitForSingleObject(desk.proc,150000)==0,"原生命令窗口验收超时"
                rc=DWORD()
                desk.kernel.GetExitCodeProcess(desk.proc,ctypes.byref(rc))
                error=folder/"error.txt"
                assert rc.value==0,error.read_text("utf8") if error.is_file() else rc.value
                data=json.loads((folder/"result.json").read_bytes())
                data["private_windows_desktop"]=True
        else:
            data=check(folder,args.image,args.caller)
    output=json.dumps(data,ensure_ascii=False,indent=2)
    if args.report:
        args.report.write_text(output+"\n","utf8")
    print(output)
