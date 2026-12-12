"""用回放的镜头页采集关键帧、切换跟随、拖回时间轴并由正常对话框导出。"""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import cv2 as cv
import numpy as np
from PySide6 import QtWidgets as W
from PySide6.QtTest import QTest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from desktop import await_condition
from studio.project import Project
from studio.workbench_motion_export import MotionExportDialog
from studio.workbench_replay import MotionReplayWindow


def run(folder):
    project=Project.open(ROOT/"examples/bench").save_as(folder/"camera-edit")
    win=MotionReplayWindow(project)
    win.show()
    win.vision_example.click()
    await_condition(lambda:win.replay is not None and win.shots.track is not None,"视觉夹运归档未载入")
    panel=win.shots
    win.info_tabs.setCurrentWidget(panel)
    assert win.segment==1
    win.seek_time(.2)
    panel.follow.setCurrentIndex(panel.follow.findData("object:cube"))
    panel.center.click()
    await_condition(lambda:win.viewport.tools.phase.state()==win.viewport.tools.phase.State.Stopped,"对准动画未结束")
    center=np.asarray(win.viewport.center)
    cube=win.replay.state()["objects"]["cube"]
    assert np.linalg.norm(center-cube)<.0001,(center,cube,panel.follow.currentData(),win.viewport.tools.dest)
    first=win.viewport.tools.snapshot()
    panel.record.click()
    assert panel.file.exists() and len(panel.track.keyframes)==1
    win.seek_time(6.64)
    target=[65.,-66.,first[2]*.55,*win.viewport.center]
    win.viewport.tools.move(target)
    await_condition(lambda:win.viewport.tools.phase.state()==win.viewport.tools.phase.State.Stopped,"相机未到第二视角")
    panel.record.click()
    assert len(panel.track.keyframes)==2
    target[0]=72.
    win.viewport.tools.move(target)
    await_condition(lambda:win.viewport.tools.phase.state()==win.viewport.tools.phase.State.Stopped,"相机未到替换视角")
    panel.record.click()
    assert len(panel.track.keyframes)==2 and abs(panel.track.keyframes[-1].azimuth-72)<1e-5
    panel.preview.click()
    win.seek_time(3.42)
    middle=win.viewport.tools.snapshot()
    assert abs(middle[2]-np.sqrt(first[2]*target[2]))<1e-8
    assert panel.preview.isChecked() and len(win.slider.markers())==2
    win.resize(1050,665)
    QTest.qWait(150)
    assert win.grab().save(str(ROOT/"evidence/camera-track-window.png"))
    conf=panel.file
    win.select_segment(0)
    assert not panel.preview.isChecked() and not panel.track.keyframes
    win.select_segment(1)
    assert panel.file==conf and len(panel.track.keyframes)==2
    panel.preview.click()
    win.seek_time(6.64)
    export=MotionExportDialog(win)
    assert export.camera_track.isChecked() and export.options().track is panel.track
    export.start_time.setValue(.2)
    export.end_time.setValue(.96)
    export.fps.setValue(8)
    export.size.setCurrentIndex(0)
    path=folder/"camera-edit.mp4"
    export.begin(path)
    await_condition(lambda:export.proc is None,"带镜头导出没有结束",seconds=35)
    assert export.published==path,export.message.text()
    cap=cv.VideoCapture(str(path))
    count=round(cap.get(cv.CAP_PROP_FRAME_COUNT))
    cap.release()
    assert count==8
    export.close()
    win.viewport.tools.move([30,-45,.5,0,0,0])
    assert not panel.preview.isChecked()
    for _ in range(2):
        panel.list.setCurrentRow(0)
        panel.remove.click()
    assert not conf.exists() and not win.slider.markers()
    panel.demo.click()
    assert len(panel.track.keyframes)>2 and panel.preview.isChecked(),panel.info.text()
    win.seek_time(6.64)
    scene_view=win.viewport.tools.snapshot()
    demo_count=len(panel.track.keyframes)
    win.close()
    return dict(edited_two_keyframes=True, replaced_same_time=True, relative_to_cube=True,
                log_distance_midpoint=middle[2], segment_persistence=True, exported_frames=count,
                removed_last_key_persisted=True,demo_keys=demo_count,demo_view_at_6_64=scene_view)


if __name__=="__main__":
    app=W.QApplication([])
    with TemporaryDirectory(prefix="armstudio-camera-track-") as tmp:
        data=run(Path(tmp))
    doc=json.dumps(data,indent=2)
    (ROOT/"evidence/camera-track-window.json").write_text(doc+"\n",encoding="utf8")
    print(doc)
