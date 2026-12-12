"""Qt 项目菜单、R2 记录和相机原帧的归档/恢复；全程在独立临时工程进行。"""
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
import sys
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile

os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
os.environ.setdefault("QT_SCALE_FACTOR","1.5")
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.control import Session
from studio.motion_replay import MotionReplay
from studio.parameter_sweep import run_sweep
from studio.project import Project
from studio.project_archive import MANIFEST, export_archive, inspect_archive, inventory, stage_import
from studio.replay_observations import camera_tracks,ObservationPixels
from studio.ui import MainWindow
from studio.workbench_project_archive import ExportOptions


def wait(pred,note):
    end=monotonic()+30
    while not pred():
        if monotonic()>end:
            raise AssertionError(note)
        QTest.qWait(20)


def stored(project,name,content):
    path=project.root/name
    path.parent.mkdir(exist_ok=True,parents=True)
    path.write_text(content,encoding="utf8")
    return path


def pixels(log):
    motion=MotionReplay(log)
    try:
        tracks,errors=camera_tracks(log,motion)
        assert not errors and len(tracks)==1,(tracks,errors)
        track=tracks[0]
        reader=ObservationPixels(track)
        try:
            images=[]
            for frame in track["frames"]:
                image,depth=reader.color(frame),reader.depth(frame)
                assert image.shape[:2]==depth.shape==(120,160)
                images.append([round(frame["time"],5),sha256(image.tobytes()).hexdigest(),
                               sha256(depth.tobytes()).hexdigest()])
        finally:
            reader.close()
        return images
    finally:
        motion.close()


def check(tmp):
    project=Project.open(ROOT/"examples/Arm500_R2").save_as(tmp/"机器人 项目一")
    project.data["name"]="R2 相机与编码器"
    with Session(project) as baseline:
        config=list(baseline.cameras().values())
    config[0].update(width=160,height=120)
    project.data["cameras"]=config
    helper=stored(project,"scripts/个人模块.py",'def target(): return 0.24\n')
    source=stored(project,"scripts/采集.py",'from 个人模块 import target\n'
           'arm.start_recording("overhead",fps=10,depth=True)\narm.set_target("J1",target())\n'
           'arm.wait(.36)\narm.stop_recording()\n')
    canary=stored(project,"scripts/显式执行.py",'from pathlib import Path\nPath("ran-on-open").touch()\n')
    project.data["scripts"][:0]=[canary.relative_to(project.root).as_posix(),source.relative_to(project.root).as_posix()]
    project.save()
    stored(project,"材料与说明/表面参数.json",'{"roughness": 0.5}\n')
    (project.root/"空的资料夹").mkdir()
    stored(project,"firmware/builds/temp/output.hex","rebuild")
    stored(project,"input/gamepad-state.json","transient")
    stored(project,"firmware/logs/serial-sample.jsonl",'{"event":"closed"}\n')
    stored(project,"input/recordings/试车.jsonl",'{"sample":"saved input"}\n')
    host=MainWindow(project)
    host.resize(780,480)
    host.show()
    host.script_clock.setChecked(True)
    host.run_script(source)
    wait(lambda:not host.runner.active,"R2 真实采集未结束")
    log=host.runner.last_record
    raw=pixels(log)
    assert len(raw)>=4 and raw[0][1]!=raw[-1][1]
    log_rel=log.relative_to(project.root)
    manifest=run_sweep(project,source.relative_to(project.root).as_posix(),"kp:J1",[2.,4.],"J1")
    sweep=json.loads(manifest.read_text(encoding="utf8"))
    assert sweep["status"]=="completed",sweep
    experiment_logs=sorted((manifest.parent/"runs").glob("*.jsonl"))
    trial_images=[pixels(path) for path in experiment_logs]
    assert len(trial_images)==2
    relative_trials=[p.relative_to(project.root) for p in experiment_logs]
    editor=host.show_tool("editor")
    editor.open_path(source)
    cursor=editor.code.textCursor()
    cursor.movePosition(G.QTextCursor.MoveOperation.End)
    cursor.insertText("# 未保存的当前草稿")
    editor.code.setTextCursor(cursor)
    assert editor.code.document().isModified()
    act_out=host.findChild(G.QAction,"action_archive_export")
    act_in=host.findChild(G.QAction,"action_archive_import")
    assert act_in and act_out
    src=tmp/"只含源.zip"
    full=tmp/"完整 R2 工程.armstudio.zip"
    def option(full_mode):
        d=W.QApplication.activeModalWidget()
        if not isinstance(d,ExportOptions):
            C.QTimer.singleShot(5,lambda:option(full_mode))
            return
        assert d.save_first.isVisible() and not d.save_first.isChecked()
        if full_mode:
            d.all.setChecked(True)
            assert d.grab().save(str(ROOT/"evidence/project-archive.png"))
        d.findChild(W.QDialogButtonBox).button(W.QDialogButtonBox.StandardButton.Ok).click()
    for path,records in ((src,False),(full,True)):
        C.QTimer.singleShot(10,lambda f=records:option(f))
        with patch.object(W.QFileDialog,"getSaveFileName",return_value=(str(path),"")):
            act_out.trigger()
        assert path.is_file(),host.console.toPlainText()[-500:]
    s=inspect_archive(src); f=inspect_archive(full)
    source_names={item["path"] for item in s["files"]}
    full_names={item["path"] for item in f["files"]}
    assert "scripts/个人模块.py" in source_names and "材料与说明/表面参数.json" in source_names
    assert source_names<full_names and not any(n.startswith(("runs/","experiments/")) for n in source_names)
    assert "firmware/builds/temp/output.hex" not in full_names and "input/gamepad-state.json" not in full_names
    assert {"firmware/logs/serial-sample.jsonl","input/recordings/试车.jsonl"}<=full_names-source_names
    assert sum(p.endswith(".stl") for p in source_names)==21
    assert "# 未保存" not in source.read_text(encoding="utf8") and editor.code.document().isModified()
    # On Windows even an idle producer with an open writable handle must not be packaged.
    previous=sha256(full.read_bytes()).hexdigest()
    if os.name=="nt":
        with log.open("ab"):
            try:
                export_archive(project,full,records=True)
            except ValueError as exc:
                assert "正在写入" in str(exc)
            else:
                raise AssertionError("归档接受了正在写入的记录")
            export_archive(project,tmp/"录制时仅源.zip",records=False)
        assert sha256(full.read_bytes()).hexdigest()==previous
    root_dest=tmp/"换机 位置"
    root_dest.mkdir()
    restored=root_dest/"完整恢复"
    restored.mkdir()
    def open_into(package,dest):
        with patch.object(W.QFileDialog,"getOpenFileName",return_value=(str(package),"")), \
             patch.object(W.QFileDialog,"getExistingDirectory",return_value=str(dest)):
            act_in.trigger()
    broken=tmp/"坏数据.zip"
    with ZipFile(src) as z, ZipFile(broken,"w",compression=ZIP_DEFLATED) as bad:
        for name in z.namelist():
            raw_data=z.read(name)
            if name=="project/scripts/个人模块.py":
                raw_data=bytes([raw_data[0]^1])+raw_data[1:]
            bad.writestr(name,raw_data)
    open_into(broken,restored)
    assert host.project.root==project.root and editor.isVisible() and editor.code.document().isModified()
    assert not any(restored.iterdir()) and "校验失败" in host.console.toPlainText()
    def respond(answer):
        box=W.QApplication.activeModalWidget()
        if isinstance(box,W.QMessageBox):
            box.button(answer).click()
        else:
            C.QTimer.singleShot(8,lambda:respond(answer))
    C.QTimer.singleShot(8,lambda:respond(W.QMessageBox.StandardButton.Cancel))
    open_into(full,restored)
    assert host.project.root==project.root and not any(restored.iterdir()) and editor.code.document().isModified()
    C.QTimer.singleShot(8,lambda:respond(W.QMessageBox.StandardButton.Discard))
    open_into(full,restored)
    assert host.project.root==restored and host.session.clock==0 and not host.runner.active
    assert "J1_MT6701" in host.session.sensors() and "overhead" in host.session.cameras()
    assert (restored/"空的资料夹").is_dir() and not (restored/"ran-on-open").exists()
    for row in f["files"]:
        sha=sha256((restored/row["path"]).read_bytes()).hexdigest()
        assert sha==row["sha256"]==sha256((project.root/row["path"]).read_bytes()).hexdigest()
    # Remove the old path from resolution before using scenes or camera archives from the new location.
    moved=tmp/"原工程移开"
    project.root.rename(moved)
    assert pixels(restored/log_rel)==raw
    assert [pixels(restored/path) for path in relative_trials]==trial_images
    assert host.session.capture("overhead")["bgr"].shape==(120,160,3)
    target=root_dest/"仅工程源"
    stage=stage_import(src,target)
    only=stage.publish()
    with Session(only) as arm:
        assert not (target/"runs").exists() and arm.sensors()["J1_MT6701"]["bits"]==14
    # Cancellation and an occupied destination preserve previously published bytes.
    cancel=Event()
    old=sha256(src.read_bytes()).hexdigest()
    try:
        export_archive(only,src,cancelled=cancel.is_set,progress=lambda *_:cancel.set())
    except InterruptedError:
        pass
    else:
        raise AssertionError("导出没有取消")
    assert sha256(src.read_bytes()).hexdigest()==old
    cancel.clear()
    cancelled_dest=root_dest/"中途取消"
    try:
        stage_import(full,cancelled_dest,cancelled=cancel.is_set,progress=lambda *_:cancel.set())
    except InterruptedError:
        assert not cancelled_dest.exists()
    else:
        raise AssertionError("恢复没有取消")
    changed=only.root/"new-during-export.txt"
    def insert_new(*_):
        if not changed.exists():
            changed.write_text("created by a separate editor",encoding="utf8")
    try:
        export_archive(only,src,progress=insert_new)
    except ValueError as exc:
        assert "发生变化" in str(exc)
    else:
        raise AssertionError("未发现并发增加的工程文件")
    assert sha256(src.read_bytes()).hexdigest()==old and changed.exists()
    occupied=root_dest/"已有内容"
    occupied.mkdir()
    marker=occupied/"user.txt"; marker.write_text("original")
    try:
        stage_import(full,occupied)
    except ValueError:
        assert marker.read_text()=="original"
    else:
        raise AssertionError("非空目录被接受")
    assert host.close()
    return dict(qt_platform=W.QApplication.platformName(),scale_factor=host.devicePixelRatioF(),
           source_project="Arm500_R2",source_files=len(s["files"]),source_bytes=sum(r["bytes"] for r in s["files"]),
           source_zip_bytes=src.stat().st_size,all_files=len(f["files"]),all_bytes=sum(r["bytes"] for r in f["files"]),
           full_zip_bytes=full.stat().st_size,stl_meshes=21,motor_encoders=["J1_MT6701","J2_MT6701"],
           camera="overhead",camera_shape=[120,160],camera_frames=len(raw),camera_range_s=[raw[0][0],raw[-1][0]],
           color_and_depth_sha256_unchanged=True,sweep_recordings=[len(t) for t in trial_images],
           relocated_without_old_source=True,dirty_import_cancel_preserved=True,partial_export_preserved_old_zip=True,
           concurrent_writer_rejected=os.name=="nt",concurrent_new_file_rejected=True,
           import_cancel_kept_destination_absent=True,wrong_hash_rejected=True,occupied_folder_preserved=True,
           automatic_script_execution=False,example_B125_inventory=inventory(Project.open(ROOT/"examples/V1_B125")))


if __name__=="__main__":
    app=W.QApplication([])
    if app.platformName()=="offscreen" and os.name=="nt":
        font=Path(os.environ["WINDIR"])/"Fonts/msyh.ttc"
        fid=G.QFontDatabase.addApplicationFont(str(font))
        app.setFont(G.QFont(G.QFontDatabase.applicationFontFamilies(fid)[0],10))
    app.setQuitOnLastWindowClosed(False)
    with TemporaryDirectory() as temp:
        report=check(Path(temp))
    (ROOT/"evidence/project-archive.json").write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n","utf8")
    print(json.dumps(report,ensure_ascii=True,indent=2))
