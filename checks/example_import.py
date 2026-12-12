"""Exercise explicit example upgrades from the real gallery, with a private old project and actual F5."""
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch

from PySide6 import QtCore as C,QtGui as G,QtWidgets as W
from PySide6.QtTest import QTest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio import example_import as ei
from studio.example_workspace import copy_template
from studio.project import Project
from studio.ui import MainWindow
from studio.workbench_examples import ExamplesDialog
from gamepad_f5 import sender_mode, stop_sender

SCRIPT="scripts/05_csv_experiment.py"
INPUT="data/肩轴试验.csv"


def experiment(host,example="bench",script=SCRIPT):
    host.findChild(G.QAction,"action_examples").trigger()
    dlg=host._example_library
    dlg.select(next(i for i,e in enumerate(dlg.entries) if e["id"]==example))
    dlg.experiment.setCurrentIndex(next(i for i in range(dlg.experiment.count()) if tuple(dlg.experiment.itemData(i))==("script",script)))
    assert dlg.add_experiment.isVisible()
    return dlg


def confirm(dlg,button):
    seen=[]
    def choose():
        box=W.QApplication.activeModalWidget()
        assert isinstance(box,W.QMessageBox)
        seen.append(box.informativeText())
        if button=="apply":
            next(b for b in box.buttons() if box.buttonRole(b)==W.QMessageBox.ButtonRole.AcceptRole).click()
        else:
            box.button(button).click()
    C.QTimer.singleShot(20,choose)
    dlg.add_experiment.click()
    assert seen
    return seen[0]


def old_project(path):
    p=copy_template(ROOT/"examples/bench",path)
    for rel in (SCRIPT,INPUT):
        (p.root/rel).unlink()
    p.data["scripts"].remove(SCRIPT)
    p.data["name"]="我的旧实验 · 位置任意"
    p.save()
    return p


def start(host,script):
    host._populate_scripts(script)
    editor=host.show_tool("editor")
    assert editor.path==host.project.root/script
    assert editor.actions["run"].shortcut().toString()=="F5"
    editor.actions["run"].trigger()
    return editor


def wait_for(test):
    end=monotonic()+15
    while not test():
        QTest.qWait(10)
        assert monotonic()<end


def finished(host):
    wait_for(lambda:not host.runner.active)
    assert host.runner.last_result=="脚本完成",host.console.toPlainText()
    return [json.loads(line) for line in Path(host.runner.last_record).read_text("utf8").splitlines()]


def run_script(host):
    host.script_clock.setChecked(True)
    start(host,SCRIPT)
    events=finished(host)
    host.script_clock.setChecked(False)
    saved=next(e["sha256"] for e in events if e.get("event")=="project_input")
    actual=sha256((host.project.root/INPUT).read_bytes()).hexdigest()
    assert saved==actual
    angle=next(e["value"] for e in events if e.get("event")=="measurement" and e["name"]=="结束时肩轴实际角")
    return {"input_sha256":actual,"shoulder_deg":angle}


def upgrade_robot_examples(host,folder):
    gamepad="scripts/04_live_gamepad.py"
    observe="scripts/06_observe_motion.py"
    board="scripts/07_board_feedback.py"
    def old_copy(template,name,missing):
        project=copy_template(ROOT/"examples"/template,folder/name)
        for rel in missing:
            (project.root/rel).unlink()
            project.data["scripts"].remove(rel)
        project.data["name"]=name
        project.data["sensors"]=[]  # The three upgraded scripts need no simulated encoder.
        project.save()
        return project
    def add(example,script):
        dialog=experiment(host,example,script)
        message=confirm(dialog,"apply")
        dialog.hide()
        assert script in Project.open(host.project.root).data["scripts"]
        return message
    v1=old_copy("V1_B125","我的老一代 手柄分支",[gamepad])
    mapping=v1.root/"input/gamepad.json"
    setup=json.loads(mapping.read_bytes())
    setup["deadzone"]=.21
    raw=json.dumps(setup,indent=2).encode()
    mapping.write_bytes(raw)
    own_script=v1.root/v1.data["scripts"][0]
    personal=own_script.read_bytes()+b"\n# my original arm control\n"
    own_script.write_bytes(personal)
    host.open_project(v1.root)
    assert "松开使能并回中" in add("v1",gamepad)
    assert mapping.read_bytes()==raw and own_script.read_bytes()==personal
    source=v1.root/"input/gamepad-state.json"
    assert not source.exists()
    def targets():
        return [host.session.joints()[name]["target"] for name in ("J1","J2")]
    initial=targets()
    editor=start(host,gamepad)
    finished(host)
    assert targets()==initial and "快照文件不存在" in editor.output.toPlainText()
    def mode(action):
        sender_mode(v1.root,action)
    mode("on")
    publisher=subprocess.Popen([sys.executable,str(ROOT/"checks/gamepad_f5.py"),"--sender",str(v1.root)])
    try:
        wait_for(source.is_file)
        editor=start(host,gamepad)
        wait_for(lambda:"neutral　源" in editor.output.toPlainText())
        assert targets()==initial
        mode("center")
        wait_for(lambda:"ready　源" in editor.output.toPlainText())
        mode("on")
        wait_for(lambda:targets()[0]>.028 and targets()[1]<-.018)
        moving=targets()
        mode("center")
        QTest.qWait(220)
        held=targets()
        QTest.qWait(140)
        assert held==targets()
        mode("silent")
        finished(host)
        assert "手柄输入已停止" in editor.output.toPlainText() and targets()==held
    finally:
        try:
            status=stop_sender(v1.root,publisher)
        finally:
            if host.runner.active:
                host.runner.stop()
    r2=old_copy("Arm500_R2","我的 R2 历史副本",[observe,board])
    host.open_project(r2.root)
    assert "overhead" in add("r2",observe)
    host.script_clock.setChecked(True)
    start(host,observe)
    records=finished(host)
    ref=next(e["index"] for e in records if e.get("event")=="camera_recording")
    index=r2.root/"runs"/ref
    frames=[json.loads(line) for line in index.read_text("utf8").splitlines()]
    assert len(frames)==6 and all(f["name"]=="overhead" and (index.parent/f["depth_file"]).is_file() for f in frames)
    assert abs(frames[-1]["time"]-frames[0]["time"]-.2)<1e-9
    assert len([e for e in records if e.get("event")=="measurement" and e["name"]=="方块位移"])==6
    assert "标定" in add("r2",board)
    editor=start(host,board)
    finished(host)
    assert "未共享串口" in editor.output.toPlainText()
    blank=Project.create(folder/"没有机械臂与相机的工程")
    blank.data["scene"]=[o for o in blank.data["scene"] if o["name"]!="cube"]
    blank.data["cameras"]=[]
    blank.data["sensors"]=[]
    blank.save()
    host.open_project(blank.root)
    dlg=experiment(host,"r2",observe)
    dlg.add_experiment.click()
    assert "cube" in dlg.status.text() and not (blank.root/observe).exists()
    dlg.hide()
    blank.data["scene"]=r2.data["scene"]
    blank.save()
    host.open_project(blank.root)
    dlg=experiment(host,"r2",observe)
    dlg.add_experiment.click()
    assert "overhead" in dlg.status.text() and not (blank.root/observe).exists()
    dlg.hide()
    add("r2",board)
    editor=start(host,board)
    finished(host)
    assert "未共享串口" in editor.output.toPlainText()
    return dict(v1_renamed_old_project=True,preserved_mapping_and_script=True,sender_exit_code=status,
                missing_publisher_targets_rad=initial,software_active_targets_rad=moving,
                released_and_stale_targets_rad=held,r2_observation_frames=len(frames),
                r2_frame_span_s=round(frames[-1]["time"]-frames[0]["time"],6),r2_named_samples=6,
                required_camera_and_object_checked=True,board_without_port="unbound",
                board_on_fixed_model_without_virtual_instruments=True)


def exercise(folder):
    p=old_project(folder/"中文 旧副本")
    source=ROOT/"examples/bench"
    source_before=[(source/r).read_bytes() for r in (SCRIPT,INPUT,"project.json")]
    owned=p.root/p.data["scripts"][0]
    owned.write_bytes(owned.read_bytes()+b"\n# personal change on disk\n")
    old_bytes=owned.read_bytes()
    user_file=p.root/"data/我的记录.txt"
    user_file.write_bytes(b'my input')
    host=MainWindow(p)
    host.show()
    try:
        editor=host.show_tool("editor")
        assert editor.path==owned
        editor.code.appendPlainText("# edit in progress")
        dlg=experiment(host)
        assert dlg.isVisible()
        msg=confirm(dlg,W.QMessageBox.StandardButton.Cancel)
        assert SCRIPT in msg and INPUT in msg and not (p.root/SCRIPT).exists() and SCRIPT not in p.data["scripts"]
        msg=confirm(dlg,"apply")
        assert msg.count("新增")==2 and p.data["scripts"].count(SCRIPT)==1 and SCRIPT in Project.open(p.root).data["scripts"]
        assert (p.root/SCRIPT).read_bytes()==source_before[0] and (p.root/INPUT).read_bytes()==source_before[1]
        assert editor.code.document().isModified() and "# edit in progress" in editor.code.toPlainText()
        assert owned.read_bytes()==old_bytes and user_file.read_bytes()==b'my input' and not host.runner.active
        manifest=(p.root/"project.json").read_bytes()
        assert confirm(dlg,W.QMessageBox.StandardButton.Close).count("已有相同内容")==2
        assert manifest==(p.root/"project.json").read_bytes()
        dlg.hide()
        assert editor.save()
        first=run_script(host)
        old=old_project(folder/"自定义 输入")
        custom=source_before[1].replace(b"-6",b"16")
        assert custom!=source_before[1]
        (old.root/INPUT).write_bytes(custom)
        assert host.open_project(old.root) is not False and host.project.root==old.root
        dlg=experiment(host)
        assert "同名内容不同" in confirm(dlg,"apply") and (old.root/INPUT).read_bytes()==custom
        dlg.hide()
        second=run_script(host)
        assert first["shoulder_deg"]<0<second["shoulder_deg"]
        second_old=old_project(folder/"已有同名用户脚本")
        script_file=second_old.root/SCRIPT
        script_file.write_bytes(b'print("personal script")\r\n')
        host.open_project(second_old.root)
        dlg=experiment(host)
        assert "同名个人脚本" in confirm(dlg,"apply") and script_file.read_bytes()==b'print("personal script")\r\n'
        assert SCRIPT not in Project.open(second_old.root).data["scripts"] and (second_old.root/INPUT).is_file()
        dlg.hide()
        host.open_project(Project.create(folder/"无肩轴").root)
        dlg=experiment(host)
        dlg.add_experiment.click()
        assert "shoulder" in dlg.status.text() and not (host.project.root/SCRIPT).exists()
        final=old_project(folder/"写入失败")
        host.open_project(final.root)
        dlg=experiment(host)
        with patch.object(Project,"save",side_effect=PermissionError("项目清单只读")):
            confirm(dlg,"apply")
        assert not (final.root/SCRIPT).exists() and not (final.root/INPUT).exists() and SCRIPT not in host.project.data["scripts"]
        dlg.hide()
        bundle=folder/"只读 便携"
        shutil.copytree(ROOT/"assets/examples",bundle/"assets/examples")
        tmp_source=bundle/"examples/bench"
        copy_template(source,tmp_source)
        ro_files=[tmp_source/r for r in (SCRIPT,INPUT,"project.json")]
        for file in ro_files:
            file.chmod(stat.S_IREAD)
        try:
            ro=ExamplesDialog(host,root=bundle)
            ro.show()
            ro.experiment.setCurrentIndex(next(i for i in range(ro.experiment.count()) if tuple(ro.experiment.itemData(i))==("script",SCRIPT)))
            assert "新增" in confirm(ro,"apply") and (final.root/SCRIPT).read_bytes()==source_before[0]
            host.open_project(tmp_source)
            ro.show()
            ro.add_experiment.click()
            assert "示例模板供读取" in ro.status.text()
            for i,file in enumerate(ro_files):
                assert file.read_bytes()==source_before[i]
            ro.close()
        finally:
            for file in ro_files:
                file.chmod(stat.S_IWRITE|stat.S_IREAD)
        probe=old_project(folder/"路径变化")
        src=Project.open(source)
        pack=dlg.entries[0]["installable"][SCRIPT]
        session=host.session
        joints=session.joints()
        plan=ei.preview(src,probe,SCRIPT,pack,session,ROOT)
        narrow=dict(joints,shoulder=dict(joints["shoulder"],maximum=0.05))
        try:
            with patch.object(session,"joints",return_value=narrow):
                ei.preview(src,probe,SCRIPT,pack,session,ROOT)
        except ValueError as exc:
            assert "控制范围" in str(exc)
        else:
            raise AssertionError("模板终点超出模型限位")
        lock=C.QLockFile(str(probe.root/".armstudio-example-import.lock"))
        assert lock.tryLock(0)
        try:
            ei.install_experiment(src,probe,SCRIPT,pack,session,ROOT,plan)
        except OSError as exc:
            assert "写锁" in str(exc)
        else:
            raise AssertionError("同时提交两个导入")
        finally:
            lock.unlock()
        (probe.root/INPUT).write_bytes(b'external edit after preview')
        try:
            ei.install_experiment(src,probe,SCRIPT,pack,session,ROOT,plan)
        except ValueError as exc:
            assert "预览后" in str(exc)
        else:
            raise AssertionError("预览过时")
        assert not (probe.root/SCRIPT).exists() and (probe.root/INPUT).read_bytes()==b'external edit after preview'
        # Declared input directory redirected to another folder must never receive writes.
        (probe.root/"data").rename(probe.root/"mine")
        elsewhere=folder/"外部数据"
        elsewhere.mkdir()
        junction=probe.root/"data"
        if os.name=="nt":
            subprocess.run(["cmd","/d","/c","mklink","/J",str(junction),str(elsewhere)],check=True,capture_output=True)
        else:
            junction.symlink_to(elsewhere,target_is_directory=True)
        try:
            ei.preview(src,probe,SCRIPT,pack,session,ROOT)
        except ValueError as exc:
            assert "链接" in str(exc)
        else:
            raise AssertionError("目录联接")
        assert not list(elsewhere.iterdir())
        assert [(source/r).read_bytes() for r in (SCRIPT,INPUT,"project.json")]==source_before
        return dict(default_csv_f5=first,personal_csv_f5=second,cancel_written_files=0,repeated_new_files=0,
                    user_script_untouched=True,unregistered_conflict_remained_unregistered=True,
                    preserved_dirty_editor=True,readonly_package_source_verified=True,
                    incompatible_model_rejected=True,manifest_failure_rolled_back=True,
                    changed_after_preview_rejected=True,external_junction_rejected=True,simultaneous_import_rejected=True,
                    v1_and_r2=upgrade_robot_examples(host,folder))
    finally:
        host.close()


if __name__=="__main__":
    with TemporaryDirectory() as t:
        os.environ["ARMSTUDIO_SETTINGS_DIR"]=str(Path(t)/"settings")
        app=W.QApplication([])
        result=exercise(Path(t))
    text=json.dumps(result,ensure_ascii=False,indent=2)
    (ROOT/"evidence/example-import.json").write_text(text+"\n",encoding="utf8")
    print(text)
