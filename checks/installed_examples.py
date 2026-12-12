"""Windows 本机发行位置验收。ACL 只施加到本次临时解压的安装副本。"""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic
import traceback
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
MARK = "个人修改仅属于甲"


def inspect_gui(install, caller, case):
    sys.path.insert(0,str(install))
    from PySide6 import QtCore as C, QtWidgets as W
    from PySide6.QtTest import QTest
    from studio.ui import MainWindow
    import runpy

    profile = Path(os.environ["ARMSTUDIO_SETTINGS_DIR"])
    working = profile/"example-projects"
    saved, failures = {}, []
    app_exec = W.QApplication.exec

    def wait(check, message):
        end = monotonic()+25
        while not check():
            if monotonic()>end:
                raise AssertionError(message)
            QTest.qWait(20)

    def inspect():
        host = next(w for w in W.QApplication.topLevelWidgets() if isinstance(w,MainWindow))
        def gallery(example, script=None):
            dlg = host._show_examples()
            i = next(i for i,e in enumerate(dlg.entries) if e["id"]==example)
            dlg.select(i)
            if script:
                ix = next(i for i in range(dlg.experiment.count()) if tuple(dlg.experiment.itemData(i))==("script",script))
                dlg.experiment.setCurrentIndex(ix)
            kind, selected = dlg.experiment.currentData()
            dlg.original.click()
            assert not dlg.isVisible(),dlg.status.text()
            return host.workbenches["editor" if kind=="script" else selected]

        def f5(e):
            e.activateWindow()
            e.code.setFocus()
            QTest.qWait(100)
            QTest.keyClick(e.code,C.Qt.Key.Key_F5)
            assert host.runner.active,(e.output.toPlainText(),host.console.toPlainText())

        def finished():
            wait(lambda: not host.runner.active,"F5 超时")
            log=host.runner.last_record
            assert log.is_relative_to(working) and json.loads(log.read_text("utf8").splitlines()[-1])["result"]=="脚本完成"
            return log.relative_to(working).as_posix()

        try:
            host.script_clock.setChecked(True)
            if case=="甲":
                assert host.project.root==working/"bench"
                editor = host.show_tool("editor")
                editor.code.appendPlainText(f"\nprint('{MARK}')")
                f5(editor)
                saved["bench"]=finished()
                assert MARK in editor.output.toPlainText()
                r2=gallery("r2")
                assert host.project.root==working/"Arm500_R2"
                host.project.data["用户参数"]="甲"
                host.save_project()
                f5(r2)
                saved["r2"]=finished()
                panel=gallery("v1")
                assert host.project.root==working/"V1_B125"
                source=host.project.root/"input/gamepad-state.json"
                assert Path(panel.file_path.text())==source
                panel.deadzone.setValue(.18)
                panel.save_button.click()
                mapping=json.loads((host.project.root/"input/gamepad.json").read_text("utf8"))
                assert abs(mapping["deadzone"]-.18)<1e-12, mapping
                pad=gallery("v1","scripts/04_live_gamepad.py")
                from studio.gamepad_exchange import Publisher
                writer=Publisher(source)
                enable=False
                heartbeat=C.QTimer(interval=35)
                heartbeat.timeout.connect(lambda:writer.publish({"LX":.65} if enable else {},enable))
                writer.publish({},False)
                heartbeat.start()
                try:
                    f5(pad)
                    wait(lambda:"ready　源" in pad.output.toPlainText(),"手柄脚本未确认个人目录中的中位输入")
                    assert str(source) in pad.output.toPlainText()
                    enable=True
                    wait(lambda:host.session.joints()["J1"]["target"]>.01,"F5 没有从个人工程读取 LX")
                    saved["v1_measured_target_rad"]=host.session.joints()["J1"]["target"]
                finally:
                    heartbeat.stop()
                    writer.publish({},False)
                QTest.keyClick(pad.code,C.Qt.Key.Key_F5,C.Qt.KeyboardModifier.ShiftModifier)
                assert not host.runner.active
                saved["v1"]=host.runner.last_record.relative_to(working).as_posix()
                dlg=host._show_examples()
                dlg.select(next(i for i,e in enumerate(dlg.entries) if e["id"]=="bench"))
                fresh=caller/"独立 实验"
                dlg.enter("copy",fresh)
                assert host.project.root==fresh and MARK not in (fresh/"scripts/01_joints.py").read_text("utf8")
                assert not (fresh/"runs").exists()
                saved["fresh_template"]=True
            elif case=="乙":
                assert host.project.root==working/"V1_B125"
                host.open_project(install/"examples/bench")
                assert host.project.root==working/"bench"
                assert MARK not in (working/"bench/scripts/01_joints.py").read_text("utf8") and not (working/"bench/runs").exists()
                gallery("r2")
                assert "用户参数" not in host.project.data
                saved["second_profile_isolated"]=True
            elif case=="只读":
                from studio.project import atomic_write
                from unittest.mock import patch
                from uuid import uuid4
                import stat
                assert host.project.root==caller/"显式只读工程"
                script=host.project.root/"scripts/01_joints.py"
                previous=script.read_bytes()
                t=monotonic()
                try:
                    atomic_write(script,b"unwritable")
                    raise AssertionError("只读目录接受了写入")
                except PermissionError as exc:
                    assert str(script)==exc.filename
                saved["direct_denial_ms"]=round(1000*(monotonic()-t),2)
                ed=host.show_tool("editor")
                ed.code.appendPlainText("# 只读工程中的草稿")
                ed.activateWindow()
                ed.code.setFocus()
                QTest.qWait(100)
                t=monotonic()
                QTest.keyClick(ed.code,C.Qt.Key.Key_F5)
                assert not host.runner.active and "无法写入" in host.console.toPlainText()
                assert ed.code.document().isModified() and script.read_bytes()==previous
                ed.code.document().setModified(False)  # 已核对保留的草稿；测试退出时无需保存。
                live=[]
                C.QTimer.singleShot(0,lambda:live.append(True))
                wait(lambda:live,"F5 错误后 Qt 事件循环没有响应")
                saved["f5_denial_and_ui_tick_ms"]=round(1000*(monotonic()-t),2)
                assert max(saved["direct_denial_ms"],saved["f5_denial_and_ui_tick_ms"])<1500
                ed.open_path(script)
                assert ed.code.toPlainText()==previous.decode("utf-8-sig").replace("\r\n","\n")
                QTest.keyClick(ed.code,C.Qt.Key.Key_F5)
                assert not host.runner.active and "runs" in host.console.toPlainText().splitlines()[-1]
                saved["unchanged_f5_denied_run_directory"]=True
                dest=caller/"目标保留.txt"
                dest.write_bytes(b"before")
                dest.chmod(stat.S_IREAD)
                try:
                    try:
                        atomic_write(dest,b"blocked")
                        raise AssertionError("只读目标被替换")
                    except PermissionError:
                        pass
                    assert dest.read_bytes()==b"before" and not list(caller.glob(".armstudio-*.tmp"))
                finally:
                    dest.chmod(stat.S_IREAD|stat.S_IWRITE)
                first,second=uuid4(),uuid4()
                collision=caller/(".armstudio-"+first.hex+".tmp")
                collision.write_bytes(b"other writer")
                with patch("studio.project.uuid4",side_effect=[first,second]):
                    atomic_write(dest,b"replaced")
                assert collision.read_bytes()==b"other writer" and dest.read_bytes()==b"replaced"
                saved["replace_denial_cleaned_temp_and_collision_retried"]=True
            else:
                assert host.project.root==working/"bench" and MARK in (host.project.root/"scripts/01_joints.py").read_text("utf8")
                host.open_project(install/"examples/Arm500_R2")
                assert host.project.data["用户参数"]=="甲"
                saved["personal_edits_reopened"]=True
            saved["case"]=case
        except BaseException:
            failures.append(traceback.format_exc())
        finally:
            host.runner.stop()
            W.QApplication.instance().quit()
    def scheduled():
        C.QTimer.singleShot(160,inspect)
        return app_exec()
    W.QApplication.exec = staticmethod(scheduled)
    sys.argv=[str(install/"main.py")]
    if case=="乙":
        sys.argv.append(str(install/"examples/V1_B125/project.json"))
    if case=="只读":
        sys.argv.append(str(caller/"显式只读工程"))
    runpy.run_path(sys.argv[0])["main"]()
    if failures:
        raise AssertionError(failures[0])
    print(json.dumps(saved,ensure_ascii=False))


def hashes(folder):
    return {p.relative_to(folder).as_posix():sha256(p.read_bytes()).hexdigest() for p in folder.rglob("*") if p.is_file()}


def checkout_payload(install, runtime_zip):
    # 当前源码配用正式 ZIP 的完整内嵌解释器，以便在制作新的发行 ZIP 前验收。
    from importlib.util import spec_from_file_location, module_from_spec
    for item in ("studio","examples","assets/examples"):
        shutil.copytree(ROOT/item,install/item,ignore=shutil.ignore_patterns("__pycache__","runs","recordings","experiments"))
    shutil.copyfile(ROOT/"main.py",install/"main.py")
    spec=spec_from_file_location("portable_builder",ROOT/"tools/build_portable.py")
    builder=module_from_spec(spec)
    spec.loader.exec_module(builder)
    builder.write_launcher(install)
    with ZipFile(runtime_zip) as z:
        for info in z.infolist():
            if not info.filename.startswith("ArmStudio/runtime/") or info.is_dir():
                continue
            target=install/info.filename.removeprefix("ArmStudio/")
            target.parent.mkdir(parents=True,exist_ok=True)
            with z.open(info) as src,target.open("wb") as out:
                shutil.copyfileobj(src,out)


def run(base, runtime_zip, release):
    install,caller=base/"解压 软件"/"ArmStudio",base/"调用者 中文目录"
    caller.mkdir()
    if release:
        with ZipFile(release) as z:
            z.extractall(install.parent)
    else:
        checkout_payload(install,runtime_zip)
    before=hashes(install/"examples")
    locked=caller/"显式只读工程"
    shutil.copytree(install/"examples/bench",locked)
    sid=subprocess.check_output(["whoami","/user","/fo","csv","/nh"],encoding="oem").strip().split(",")[-1].strip('"')
    def acl(folder,*args):
        subprocess.run(["icacls",str(folder),*args],capture_output=True,check=True)
    results=[]
    try:
        for folder in (install,locked):
            acl(folder,"/deny",f"*{sid}:(OI)(CI)(WD,AD,WEA,WA,DC,DE)")
        assert (install/"examples/bench/project.json").read_bytes()
        try:
            (install/"examples/bench/测试写权限").write_bytes(b"x")
        except PermissionError:
            pass
        else:
            raise AssertionError("本次安装位置实际上可写")
        for case in ("甲","乙","再开","只读"):
            profile=base/("用户乙" if case=="乙" else "用户甲")
            env=dict(os.environ,ARMSTUDIO_SETTINGS_DIR=str(profile),PYTHONUTF8="1",PYTHONNOUSERSITE="1")
            p=subprocess.run([str(install/"runtime/python.exe"),"-X","utf8",str(Path(__file__).resolve()),
                              "--child",str(install),str(caller),case],cwd=caller,env=env,capture_output=True,
                             encoding="utf8",timeout=75)
            assert p.returncode==0,(case,p.stdout,p.stderr)
            results.append(json.loads(p.stdout.strip().splitlines()[-1]))
        from textwrap import dedent
        personal=caller/"独立 实验"
        (personal/"scripts/启动路径.py").write_text(dedent('''\
            from pathlib import Path
            assert Path.cwd()==Path(arm.project_dir())
            print("LAUNCHER_OK")
            '''),encoding="utf8")
        launchers=[install/"start.cmd"]
        if (ROOT/".venv/Scripts/python.exe").is_file():
            launchers.append(ROOT/"start.cmd")
        for cmd in launchers:
            result=subprocess.run([str(cmd),"独立 实验","--script","scripts/启动路径.py"],cwd=caller,
                                  capture_output=True,encoding="utf8",errors="replace",timeout=35,input="\n")
            assert result.returncode==0 and "LAUNCHER_OK" in result.stdout,(result.stderr,result.stdout)
        assert hashes(install/"examples")==before
    finally:
        for folder in (install,locked):
            acl(folder,"/remove:d","*"+sid)
    return dict(source=release.name if release else "当前源码与 "+runtime_zip.name+" 内嵌 runtime",
                acl="实际 Windows 用户 SID 拒绝写入和删除，继承到整个临时安装；已验证能读和不能写",
                profiles="同一 Windows 账户，两个独立的用户配置目录",cases=results,
                unchanged_template_files=len(before),relative_path_launchers=len(launchers))


if __name__=="__main__":
    ap=argparse.ArgumentParser()
    group=ap.add_mutually_exclusive_group(required=True)
    group.add_argument("--runtime-zip",type=Path)
    group.add_argument("--release",type=Path)
    group.add_argument("--child",nargs=3)
    args=ap.parse_args()
    if args.child:
        root,caller,case=args.child
        inspect_gui(Path(root),Path(caller),case)
    else:
        with TemporaryDirectory(prefix="ArmStudio 发行验收 ") as temp:
            output=run(Path(temp),args.runtime_zip,args.release)
        text=json.dumps(output,ensure_ascii=False,indent=2)
        (ROOT/"evidence/installed-examples.json").write_text(text+"\n",encoding="utf8")
        print(text)
