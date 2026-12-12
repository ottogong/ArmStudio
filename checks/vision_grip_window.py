"""从真实 Qt 按钮打开视觉样例，检查观测跳转、持帧、切换及窄窗。"""
import argparse
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.project import Project
from studio.workbench_replay import MotionReplayWindow


def loaded(window):
    until=monotonic()+30
    while window.loader is not None and monotonic()<until:
        QTest.qWait(20)
        sleep(.005)
    assert window.replay is not None,window.message.text()


def choose_frame(window,index):
    box=window.frame_box
    box.showPopup()
    QTest.qWait(65)
    view=box.view()
    QTest.keyClick(view,C.Qt.Key.Key_Home)
    for _ in range(index):
        QTest.keyClick(view,C.Qt.Key.Key_Down)
    QTest.keyClick(view,C.Qt.Key.Key_Return)
    QTest.qWait(45)


def verify(folder,image):
    window=MotionReplayWindow(Project.create(folder/"empty"))
    window.show()
    try:
        QTest.mouseClick(window.vision_example,C.Qt.MouseButton.LeftButton)
        loaded(window)
        assert window.replay.info["script"]=="05_vision_grip_transfer.py"
        assert window.camera_tab.isVisible() and window.camera_image.image.isNull()
        times=[.2,6.64,13.08,13.38]
        index=window.observations
        assert list(window.frame_times)==times
        for i,t in enumerate(times):
            choose_frame(window,i)
            assert window.time_s==t and not window.playing and window.segment==index["segment"],(i,t,window.time_s,window.frame_box.currentIndex(),window.segment)
            assert window.camera_image.image==G.QImage(str(index["frames"][i]["path"]))
            assert f"{t:.2f} s" in window.frame_text.text()
        window.seek_time(6.63)
        assert window.last_frame==0 and "张开退让复测" in window.event_text.toPlainText()
        window.seek_time(6.64)
        assert window.last_frame==1 and "需要重抓" in window.event_text.toPlainText()
        assert "21.7" in window.frame_text.text() and "余差" in window.frame_text.text()
        window.select_segment(0)
        assert window.camera_image.image.isNull() and not window.event_text.toPlainText()
        choose_frame(window,1)
        assert window.segment==index["segment"] and window.time_s==6.64
        window.resize(820,510)
        QTest.qWait(120)
        size=window.size()
        assert size.width()<=830 and size.height()<=520,(size,window.minimumSizeHint())
        assert window.camera_image.width()>100 and window.camera_image.height()>55
        assert window.frame_box.isVisibleTo(window) and window.event_text.isVisibleTo(window)
        window.resize(1100,680)
        QTest.qWait(100)
        if image:
            assert window.grab().save(str(image))
        # Exercise the legal ordering where the CPU log finishes before the next display tick.
        window.timer.stop()
        QTest.mouseClick(window.example,C.Qt.MouseButton.LeftButton)
        loaded(window)
        assert window.replay.info["script"]=="04_grip_transfer.py" and window.observations is None
        assert window.info_tabs.indexOf(window.camera_tab)==-1 and not window.camera_tab.isVisible()
        window.seek_time(3.5)
        assert len(window.times)>100 and window.time_s==3.5,window.message.text()
        assert window.viewport.dirty and window.viewport.image.isNull()
        started=monotonic()
        window.timer.start()
        while (window.viewport.image.isNull() or window.viewport.dirty) and monotonic()-started<5:
            QTest.qWait(10)
        assert not window.viewport.image.isNull() and not window.viewport.dirty,window.message.text()
        return dict(sample="vision-transfer.jsonl",observations_s=times,compact_size=[size.width(),size.height()],
                new_model_ready_before_first_render=True,first_present_wait_s=round(monotonic()-started,4),
                held_prior_image=True,exact_image_pixels_after_jump=True,reset_segment_hides_image=True,
                correction_event_replayed=True,ordinary_log_without_camera=True)
    finally:
        window.close()


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report",type=Path,default=ROOT/"evidence/r2-vision-grip-window.json")
    parser.add_argument("--image",type=Path,help="选填，将相机与回放窗口截图保存到此处")
    args=parser.parse_args()
    app=W.QApplication([])
    app.setQuitOnLastWindowClosed(False)
    with TemporaryDirectory() as tmp:
        data=verify(Path(tmp),args.image if args.image else
                    (ROOT/"evidence/r2-vision-grip-window.png" if args.report==ROOT/"evidence/r2-vision-grip-window.json" else None))
    result=json.dumps(data,indent=2,ensure_ascii=False)
    args.report.write_text(result+"\n",encoding="utf8")
    print(result)
