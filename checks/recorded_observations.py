"""从普通 F5 录制三段相机，经移动工程、读像素、导出影片和扫描试次复查。"""
import argparse
import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory

import cv2 as cv
import numpy as np
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from desktop import await_condition
from studio.motion_export import render_animation
from studio.motion_replay import MotionReplay
from studio.parameter_sweep import read_experiment, run_sweep
from studio.project import Project
from studio.replay_observations import camera_tracks
from studio.ui import MainWindow
from studio.workbench_motion_export import MotionExportDialog
from studio.workbench_replay import MotionReplayWindow


SCRIPT = '''arm.reset()
arm.start_recording("overhead", 10, depth=True)
arm.set_target("shoulder", .19)
arm.wait(.32)
print("蓝色工具第一次经过")
arm.stop_recording()
arm.start_recording("overhead", 15, depth=False)
arm.set_target("elbow", -.21)
arm.wait(.24)
print("这一段只有彩色")
arm.reset()
arm.start_recording("overhead", 8, depth=True)
arm.wait(.26)
print("复位后的采集")
'''


def close_to(value,target):
    return abs(value-target)<1e-7


def verify(folder,screenshot):
    project=Project.open(ROOT/"examples/bench").save_as(folder/"自己的实验")
    script=project.root/"scripts/把相机录进实验.py"
    script.write_text(SCRIPT,encoding="utf8")
    host=MainWindow(project)
    host.show()
    try:
        host.script_clock.trigger()
        editor=host.show_tool("editor")
        editor.open_path(script)
        editor.activateWindow()
        editor.code.setFocus()
        QTest.qWait(80)
        QTest.keyClick(editor.code,C.Qt.Key.Key_F5)
        assert host.runner.active, "F5 没有启动编辑器里的程序"
        await_condition(lambda:not host.runner.active,"采集脚本未结束",35)
        log=host.runner.last_record
        assert log and "脚本完成" in editor.output.toPlainText(),editor.output.toPlainText()
    finally:
        host.close()
    moved=folder/"迁移后的独立目录"
    project.root.rename(moved)
    log=moved/"runs"/log.name
    project=Project.open(moved)
    w=MotionReplayWindow(project)
    w.show()
    try:
        w.load(log)
        await_condition(lambda:w.loader is None,"载入录像超时",25)
        assert w.replay and len(w.tracks)==3,w.source_info.toolTip()
        assert [t["segment"] for t in w.tracks]==[1,1,2]
        assert len({t["recording_id"] for t in w.tracks})==3
        counts=[len(t["frames"]) for t in w.tracks]
        assert counts == [4,4,3],counts
        assert w.track_box.isVisible()
        w.track_box.activated.emit(0)
        w.seek_time(.318)
        assert w.last_frame==3 and close_to(w.frame_times[3],.3)
        track=w.tracks[0]
        meta = [json.loads(s) for s in (track["directory"]/"frames.jsonl").read_text(encoding="utf8").splitlines()][3]
        cap=cv.VideoCapture(str(track["directory"]/"video.avi"))
        try:
            for _ in range(4):
                okay,bgr=cap.read()
            assert okay
        finally:
            cap.release()
        h,wi=bgr.shape[:2]
        actual=w.camera_image.image.convertToFormat(G.QImage.Format.Format_BGR888)
        packed=np.frombuffer(actual.bits(),np.uint8).reshape(h,actual.bytesPerLine())[:,:wi*3].reshape(h,wi,3)
        assert np.array_equal(packed,bgr)
        area=w.camera_image.image_area()
        p=area.center()
        x=(p.x()-area.left())*wi//area.width()
        y=(p.y()-area.top())*h//area.height()
        QTest.mouseClick(w.camera_image,C.Qt.MouseButton.LeftButton,pos=p)
        z=np.load(track["directory"]/meta["depth_file"],allow_pickle=False)[y,x]
        local=np.linalg.solve(np.array(meta["K"]),[x,y,1])*z
        xyz=(np.array(meta["T_world_camera"])@np.r_[local,1])[:3]*1000
        label=w.pixel_text.text()
        assert all(f"{value:.2f}" in label for value in [1000*float(z),*xyz]),label
        if screenshot:
            await_condition(lambda:not w.viewport.image.isNull() and not w.viewport.dirty,
                            "三维归档画面未绘制")
            assert w.grab().save(str(screenshot))
        w.track_box.activated.emit(1)
        assert w.segment==1 and close_to(w.time_s,.32)
        w._inspect_pixel(x,y)
        assert "未录深度" in w.pixel_text.text()
        dlg=MotionExportDialog(w)
        dlg.layout_mode.setCurrentIndex(1)
        assert dlg.observations.isEnabled() and dlg.observations.isChecked()
        settings=dlg.options()
        assert settings.experiment.recording_id==w.observations["recording_id"]
        video=folder/"选中彩色视频.mp4"
        render_animation(log,video,settings,lambda:False,lambda *_:None)
        cap=cv.VideoCapture(str(video))
        try:
            decoded=int(cap.get(cv.CAP_PROP_FRAME_COUNT))
            assert decoded==settings.frames()
            assert cap.set(cv.CAP_PROP_POS_FRAMES,decoded-1)
            okay,frame=cap.read()
            assert okay and frame.shape==(settings.height,settings.width,3)
        finally:
            cap.release()
            dlg.close()
        w.track_box.activated.emit(2)
        assert w.segment==2 and w.frame_times[0]==0 and w.camera_image.image.isNull() is False
        w.seek_time(.26)
        assert "复位后的采集" in w.event_text.toPlainText()
        w.select_segment(0)
        assert w.camera_image.image.isNull() and not w.event_text.toPlainText()
        damaged=w.tracks[1]["directory"]/"frames.jsonl"
    finally:
        w.close()
    scan=run_sweep(project,"scripts/把相机录进实验.py","kp:shoulder",[18,9],"shoulder")
    transfer=folder/"单独搬走的实验"
    shutil.copytree(scan.parent,transfer)
    for trial in read_experiment(transfer/"manifest.json")["trials"]:
        trial_log=transfer/trial["log"]
        assert trial["status"]=="success"
        replay=MotionReplay(trial_log)
        try:
            tracks,errors=camera_tracks(trial_log,replay)
            assert not errors and [len(t["frames"]) for t in tracks]==counts,errors
            assert all(t["directory"].is_relative_to(transfer/"recordings") for t in tracks)
        finally:
            replay.close()
    damaged.write_text(damaged.read_text(encoding="utf8").replace('"recording_id": "', '"recording_id": "wrong-'), encoding="utf8")
    replay=MotionReplay(log)
    try:
        tracks,errors=camera_tracks(log,replay)
        assert len(tracks)==2 and len(errors)==1 and "标识" in errors[0],errors
    finally:
        replay.close()
    return dict(recordings=counts,segments=[1,1,2],rgb_matches_mjpg_pixel_for_pixel=True,
                pixel=[x,y],depth_m=float(z),world_mm=xyz.tolist(),film_decoded_frames=decoded,
                relocated_sweep_trials=2,original_project_moved=True,missing_depth_reported=True,
                wrong_recording_id_isolated=True)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--report",type=Path)
    parser.add_argument("--screenshot",type=Path)
    args=parser.parse_args()
    app=W.QApplication([])
    app.setQuitOnLastWindowClosed(False)
    with TemporaryDirectory() as tmp:
        report=verify(Path(tmp),args.screenshot)
    result=json.dumps(report,indent=2,ensure_ascii=False)
    if args.report:
        args.report.write_text(result+"\n",encoding="utf8")
    print(result)
