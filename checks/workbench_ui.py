"""Exercise the visible editor and instrument windows through the desktop actions."""
import csv
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch

import cv2
import numpy as np
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.project import Project
from studio.ui import MainWindow
from studio.ui_widgets import FormDialog


def wait(check, label, timeout=15):
    start = monotonic()
    while not check():
        QTest.qWait(20)
        if monotonic()-start > timeout:
            raise AssertionError(label)


def trigger(win, name):
    act = win.findChild(G.QAction,name)
    assert act, name
    act.trigger()
    QTest.qWait(40)


def shot(window, tag):
    QTest.qWait(100)
    assert window.isVisible()
    assert window.grab().save(str(ROOT/"evidence"/f"workbench-{tag}.png"))


def exercise(folder):
    p = Project.open(ROOT/"examples/bench").save_as(folder/"bench")
    win = MainWindow(p)
    win.show()
    QTest.qWait(180)
    trigger(win,"action_editor")
    ed = win.workbenches["editor"]
    trigger(ed,"editor_new")
    source = p.root/"scripts"/"probe.py"
    ed.code.setPlainText("print('sample')\nraise ValueError('editor line test')\n")
    ed.code.document().setModified(True)
    with patch.object(W.QFileDialog,"getSaveFileName",return_value=(str(source),"")):
        trigger(ed,"editor_run")
    wait(lambda:"editor line test" in ed.output.toPlainText() and not win.runner.active,"脚本异常未回传")
    assert ed.code.textCursor().blockNumber()==1 and ed.code.extraSelections()
    shot(ed,"editor")
    (p.root/"scripts/helper.py").write_text("def joint(): return 'elbow'\n",encoding="utf8")
    ed.code.setPlainText("from pathlib import Path\nfrom helper import joint\n"
                         "if __name__ == '__main__':\n"
                         "    assert Path('project.json').is_file()\n"
                         "    print('反馈已读取', arm.joints()[joint()]['value'])\n"
                         "    raise SystemExit(0)\n")
    ed.code.setFocus()
    QTest.keyClick(ed.code, C.Qt.Key.Key_F5)
    wait(lambda:"反馈已读取" in ed.output.toPlainText() and not win.runner.active,"F5 运行标准 Python 入口失败")
    assert ed.output.toPlainText().rstrip().endswith("脚本完成"),ed.output.toPlainText()
    ed.code.setPlainText("print('script ready')\nwhile True:\n    pass\n")
    ed.code.document().setModified(True)
    with patch.object(W.QMessageBox,"question",return_value=W.QMessageBox.StandardButton.Cancel):
        assert not ed.close() and ed.isVisible() and ed.code.document().isModified()
    trigger(ed,"editor_run")
    wait(lambda:"script ready" in ed.output.toPlainText(),"新代码未启动")
    trigger(ed,"editor_stop")
    assert not win.runner.active and source.read_text(encoding="utf8")==ed.code.toPlainText()
    ed.code.setPlainText("frame = arm.capture('overhead')\narm.show_image('相机输出',frame['bgr'])\n")
    ed.code.document().setModified(True)
    trigger(ed,"editor_run")
    wait(lambda:"monitor" in win.workbenches and not win.runner.active,"脚本图像未显示")
    monitor = win.workbenches["monitor"]
    assert monitor.isVisible() and monitor.canvas.original.width()==640
    monitor.close()
    ed.close()
    for key in ("arduino","vision"):
        trigger(win,"action_"+key)
        assert win.workbenches[key].isVisible()
        win.workbenches[key].close()
        QTest.qWait(60)
        trigger(win,"action_"+key)
        assert win.workbenches[key].isVisible()
        win.workbenches[key].close()
    trigger(win,"action_instruments")
    lab = win.workbenches["instruments"]
    wait(lambda:lab.frame is not None,"相机画面缺失")
    original = lab.camera.currentText()
    def add_camera(dlg):
        fields = dlg.fields.widgets
        fields["name"].setText("wrist_cam")
        fields["mount"].setCurrentText("forearm")
        fields["pos"].setText("0.01 0 0.28")
        fields["fovy_deg"].setText("55")
        fields["size"].setText("320 240")
        return 1
    with patch.object(FormDialog,"exec",add_camera):
        lab.findChild(W.QPushButton,"camerasNew").click()
    assert lab.camera.currentText()=="wrist_cam"
    lab.depth.click()
    wait(lambda:lab.frame is not None and lab.frame["depth"] is not None,"深度缺失")
    depth = lab.frame["depth"]
    assert depth.shape==(240,320) and np.isfinite(depth).any() and depth.dtype==np.float32
    capture=lab.save_frame()
    assert cv2.imdecode(np.fromfile(capture/"color.png",np.uint8),cv2.IMREAD_COLOR).shape[:2]==depth.shape
    assert np.array_equal(np.load(capture/"depth_m.npy"),depth,equal_nan=True)
    lab.depth.click()
    lab.camera.setCurrentText(original)
    wait(lambda:lab.frame is not None,"相机切换失败")
    shot(lab,"camera")
    win.session.reset()
    win.session.set_target("shoulder",.5)
    trigger(win,"action_start")
    lab.record_btn.click()
    recording = lab.recording
    wait(lambda:recording.count>=5,"有效录像不足")
    lab.record_btn.click()
    video = cv2.VideoCapture(str(recording.path/"video.avi"))
    frames = int(video.get(cv2.CAP_PROP_FRAME_COUNT))
    ok, _ = video.read()
    video.release()
    assert ok and frames>=5
    lab.tabs.setCurrentIndex(1)
    def add_encoder(dlg):
        f=dlg.fields.widgets
        f["name"].setText("lab_encoder")
        f["joint"].setCurrentText("shoulder")
        f["rate_hz"].setText("50")
        f["bias"].setText("0.015")
        return 1
    with patch.object(FormDialog,"exec",add_encoder):
        lab.findChild(W.QPushButton,"sensorsNew").click()
    assert lab.sensor.currentText()=="lab_encoder"
    win.session.schedule([(.55,{"shoulder":.45}),(1.0,{"shoulder":-.2}),(1.5,{"shoulder":.12})])
    trigger(win,"action_start")
    wait(lambda:win.session.clock>1.55,"传感器曲线没有推进")
    trigger(win,"action_pause")
    wait(lambda:len(lab.plot.series)>6,"采样不足")
    shot(lab,"sensors")
    csv_path = folder/"sensor.csv"
    with patch.object(W.QFileDialog,"getSaveFileName",return_value=(str(csv_path),"")):
        lab.findChild(W.QPushButton,"exportSensors").click()
    with csv_path.open(encoding="utf-8-sig",newline="") as f:
        rows = [r for r in csv.DictReader(f) if r["sensor"]=="lab_encoder"]
    values=[float(row["value"]) for row in rows]
    assert len(rows)>6 and max(values)-min(values)>.1
    win.close()
    reopened=Project.open(p.root)
    assert any(c["name"]=="wrist_cam" and c["mount"]=="forearm" and c["width"]==320 and c["fovy_deg"]==55
               for c in reopened.data["cameras"])
    assert any(s["name"]=="lab_encoder" and s["rate_hz"]==50 for s in reopened.data["sensors"])
    assert "scripts/probe.py" in reopened.data["scripts"]
    return dict(editor_trace_line=2, f5_standard_main=True, sibling_import=True, project_working_directory=True,
                cancel_preserved_dirty=True, busy_script_aborted=True,
                remote_image_monitor=True, reopened_tool_menus=["arduino","vision"],
                camera_mount="forearm", depth_shape=list(depth.shape), saved_depth_exact=True,
                recording_readable_frames=frames, csv_samples=len(rows), encoder_range_rad=[min(values),max(values)],
                reopened_camera_sensor_and_script=True)


if __name__=="__main__":
    app=W.QApplication([])
    app.setQuitOnLastWindowClosed(False)
    with TemporaryDirectory() as tmp:
        report=exercise(Path(tmp))
    result=json.dumps(report,ensure_ascii=False,indent=2)
    (ROOT/"evidence/workbench-ui.json").write_text(result+"\n",encoding="utf8")
    print(result)
