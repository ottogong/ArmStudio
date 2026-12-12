"""Visible window navigation, camera control, sampling and teardown for a real archived run."""
import json
from math import isclose
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.project import Project
from studio.ui import MainWindow


def wait(ready,message):
    begin=monotonic()
    while not ready():
        if monotonic()-begin>30:
            raise AssertionError(message)
        QTest.qWait(16)


def run(folder):
    bench=Project.open(ROOT/"examples/bench").save_as(folder/"bench")
    owner=MainWindow(bench)
    owner.show()
    owner.run_script(bench.root/"scripts/03_push.py")
    wait(lambda:not owner.runner.active,"教学运行未结束")
    assert "脚本完成" in owner.console.toPlainText()
    live=owner.session.state()
    log=owner.runner.last_record

    other=Project.create(folder/"other")
    observer=MainWindow(other)
    observer.show()
    observer.findChild(G.QAction,"action_replay").trigger()
    window=observer.workbenches["replay"]
    with patch.object(W.QFileDialog,"getOpenFileName",return_value=(str(log),"")):
        window.browse.click()
    wait(lambda:window.loader is None,"加载没有结束")
    assert window.replay is not None,window.message.text()
    assert window.replay.info["project_name"]==bench.data["name"]
    times=window.times
    assert len(times)>=4
    window.start_button.click()
    window.next_button.click()
    assert window.index==1 and isclose(window.time_s,times[1])
    window.prev_button.click()
    assert window.index==0
    middle=(times[len(times)//2]+times[len(times)//2+1])/2
    window.seek_time(middle)
    assert window.replay.state()["interpolated"] and window.replay.state()["time"]<middle
    window.interpolate.click()
    assert not window.replay.state()["interpolated"]
    window.interpolate.click()
    window.slider.setValue(window.slider.maximum()//3)
    assert times[0]<window.time_s<times[-1]
    window.rate.setCurrentIndex(window.rate.findData(2.))
    window.play.click()
    wait(lambda:not window.playing,"2× 播放没有在段末结束")
    assert window.time_s==times[-1]
    window.seek_time(middle)
    az=window.viewport.azimuth
    QTest.mousePress(window.viewport,C.Qt.MouseButton.LeftButton,pos=C.QPoint(180,120))
    QTest.mouseMove(window.viewport,C.QPoint(215,126))
    QTest.mouseRelease(window.viewport,C.Qt.MouseButton.LeftButton,pos=C.QPoint(215,126))
    assert window.viewport.azimuth!=az
    window.home_button.click()
    QTest.qWait(90)
    assert not window.viewport.image.isNull()
    assert window.joints.rowCount()==len(live["joints"])
    assert owner.session.state()["time"]==live["time"] and owner.session.state()["joints"]==live["joints"]
    assert window.grab().save(str(ROOT/"evidence/motion-window.png"))

    old=folder/"legacy.jsonl"
    old.write_text('{"event":"start","t":0,"script":"old.py"}\n'
                   '{"event":"sample","t":0,"joints":{},"contacts":[]}\n',encoding="utf8")
    window.load(old)
    wait(lambda:window.loader is None,"旧记录没有给出结果")
    assert window.replay is None and "无法回放" in window.message.text() and window.viewport.image.isNull()
    window.load(log)
    assert window.close()
    QTest.qWait(80)
    assert window.replay is None and window.loader is None and not window.timer.isActive()
    observer.close()
    owner.close()
    return dict(sampled_pose_count=len(times),other_project_opened_embedded_model=True,
                camera_rotation=True,previous_next=True,interpolated_and_sampled=True,slider_seek=True,
                double_speed_played_to_end=True,live_session_unchanged=True,legacy_feedback=True,
                close_released_resources=True)


if __name__=="__main__":
    app=W.QApplication([])
    app.setQuitOnLastWindowClosed(False)
    with TemporaryDirectory() as tmp:
        report=run(Path(tmp))
    data=json.dumps(report,ensure_ascii=False,indent=2)
    (ROOT/"evidence/motion-window.json").write_text(data+"\n",encoding="utf8")
    print(data)
