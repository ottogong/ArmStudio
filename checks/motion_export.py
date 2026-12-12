"""实际渲染 R2 三维回放动画，检查源采样对应的端点、速度和取消。"""
from pathlib import Path
import json
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

import cv2 as cv
import numpy as np
from PySide6 import QtCore as C, QtWidgets as W
from PySide6.QtTest import QTest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from desktop import await_condition
from studio.project import Project
from studio.ui import MainWindow
from studio.workbench_motion_export import MotionExportDialog


def run(temp):
    owner = MainWindow(Project.open(ROOT/"examples/bench").save_as(temp/"demo"))
    owner.show()
    window = owner.show_tool("replay")
    window.findChild(W.QPushButton,"replayExample").click()
    await_condition(lambda: window.replay is not None, "R2 夹运示例加载失败")
    segment = window.segment
    errors = []
    path = temp/"夹运.mp4"
    # Exercise the real export button and nested Qt dialog while retaining the chosen options.
    def drive():
        try:
            dlg = W.QApplication.activeModalWidget()
            assert isinstance(dlg,MotionExportDialog)
            dlg.fps.setValue(15)
            with patch.object(W.QFileDialog,"getSaveFileName",return_value=(str(path),"MPEG-4 视频 (*.mp4)")):
                dlg.export.click()
            await_condition(lambda: dlg.proc is None,"动画编码未结束",90)
            assert dlg.published==path,dlg.message.text()
            settings.append(dlg.options())
            dlg.grab().save(str(ROOT/"evidence/motion-export-window.png"))
        except BaseException as exc:
            errors.append(exc)
        finally:
            dlg = W.QApplication.activeModalWidget()
            if dlg: dlg.reject()
    settings=[]
    C.QTimer.singleShot(40,drive)
    window.findChild(W.QPushButton,"replayExport").click()
    if errors: raise errors[0]
    config = settings[0]
    cap=cv.VideoCapture(str(path))
    assert cap.isOpened() and cap.get(cv.CAP_PROP_FPS)==15
    n=round(cap.get(cv.CAP_PROP_FRAME_COUNT))
    assert n==config.frames()
    maes=[]
    try:
        frames=[]
        for index,t in [(0,config.start),(n-1,config.end)]:
            cap.set(cv.CAP_PROP_POS_FRAMES,index)
            ok,decoded=cap.read()
            assert ok and decoded.shape==(config.height,config.width,3)
            window.replay.seek(segment,t,config.interpolate)
            v=config.view
            rgb=window.replay.render(config.width,config.height,v.azimuth,v.elevation,v.distance,v.center,
                                     collision=v.collision,axes=v.axes,trail=v.trail)
            mae=cv.absdiff(decoded,cv.cvtColor(rgb,cv.COLOR_RGB2BGR)).mean()
            maes.append(float(mae)); frames.append(decoded)
            assert mae < 5,mae
        assert np.count_nonzero(cv.absdiff(*frames)>20)>1000
    finally:
        cap.release()
    (ROOT/"evidence/r2-grip-animation.mp4").write_bytes(path.read_bytes())
    cancel_file=temp/"preserve.avi"
    cancel_file.write_bytes(b"existing video sentinel")
    dialog=MotionExportDialog(window)
    dialog.show()
    dialog.fps.setValue(60)
    dialog.begin(cancel_file)
    await_condition(lambda: dialog.progress.value()>0 or dialog.proc is None,"取消前未能开始渲染",40)
    assert dialog.proc is not None,dialog.message.text()
    dialog.dismiss.click()
    await_condition(lambda:dialog.proc is None,"取消未清理子进程")
    assert cancel_file.read_bytes()==b"existing video sentinel" and not list(temp.glob(".armstudio-video-*"))
    dialog.start_time.setValue(config.start+.125)
    dialog.end_time.setValue(config.start+.625)
    dialog.speed.setCurrentIndex(dialog.speed.findData(2.))
    dialog.fps.setValue(12)
    second=temp/"clip.avi"
    dialog.begin(second)
    await_condition(lambda:dialog.proc is None,"局部动画未完成",45)
    assert dialog.published==second,dialog.message.text()
    clip=cv.VideoCapture(str(second))
    assert round(clip.get(cv.CAP_PROP_FRAME_COUNT))==4
    clip.release()
    dialog.close(); owner.close(); QTest.qWait(50)
    return dict(source="assets/motion/r2-grip/transfer.jsonl",frames=n,fps=config.fps,
                size=[config.width,config.height],sim_range_s=[config.start,config.end],
                endpoint_mean_absolute_error=maes,trimmed_half_sec_at_two_x_frames=4,
                cancelled_preserved_prior_file=True)


if __name__ == "__main__":
    app=W.QApplication([])
    app.setQuitOnLastWindowClosed(False)
    with TemporaryDirectory() as name:
        data=run(Path(name))
    result=json.dumps(data,ensure_ascii=False,indent=2)
    (ROOT/"evidence/motion-export.json").write_text(result+"\n",encoding="utf8")
    print(result)
