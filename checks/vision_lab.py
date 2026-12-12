"""可见主窗口、脚本进程、真实 CV、同步录像和离线回放的集成核对。"""
import json
from math import dist
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile, ZIP_DEFLATED

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from PySide6 import QtWidgets as W
from PySide6.QtTest import QTest
from studio.project import Project, atomic_write
from studio.ui import MainWindow
from studio.vision import Replay, colored_tops
from desktop import await_condition


def run(tmp):
    evidence = ROOT/"evidence"
    project = Project.open(ROOT/"examples/bench").save_as(tmp/"我的工程")
    win = MainWindow(project)
    win.show()
    QTest.qWait(200)
    win.scripts.setCurrentText("04_vision_feedback.py")
    editor = win.show_tool("editor")
    assert editor.path.name == "04_vision_feedback.py"
    editor.actions["run"].trigger()
    await_condition(lambda: not win.runner.active,"视觉脚本未完成",40)
    assert "视觉条件达到" in win.console.toPlainText(),win.console.toPlainText()
    assert "脚本完成" in win.console.toPlainText().splitlines()[-1]
    monitor = win.workbenches["monitor"]
    assert monitor.isVisible() and monitor.canvas.original.width()==640
    monitor.grab().save(str(evidence/"vision-script-preview.png"))
    monitor.close()
    editor.close()
    folder = next((project.root/"runs/recordings").iterdir())
    replay = Replay(folder)
    try:
        first, last = replay.read(0), replay.read(len(replay.rows)-1)
        measured_initial = colored_tops(first)[0]["world_m"][:2]
        measured_end = colored_tops(last)[0]["world_m"][:2]
        initial_error = dist(measured_initial,[.17,.043])
        final_error = dist(measured_end,win.session.state()["objects"]["cube"][:2])
        assert initial_error < .003 and final_error < .004, (initial_error,final_error)
        assert dist(measured_initial,measured_end) >= .026
        assert all(0 <= r["time"] - r["sensors"]["shoulder_position"]["time"] <= .012 for r in replay.rows)
        clock_error = max(abs(r["time"]-first["time"]-i/first["fps"]) for i,r in enumerate(replay.rows))
        assert clock_error <= win.session.dt + 1e-9
        rows = len(replay.rows)
    finally:
        replay.close()
    shutil.copyfile(folder/"video.avi",evidence/"vision-push.avi")
    shutil.copyfile(folder/"frames.jsonl",evidence/"vision-push-index.jsonl")
    # Ship the exact camera record, including every referenced float32 depth plane.
    # The stand-alone index in evidence is retained for the joint-log analysis test.
    archive = ROOT/"assets/replays/bench-push.zip"
    archive.parent.mkdir(parents=True,exist_ok=True)
    staged = tmp/"bench-push.zip"
    with ZipFile(staged,"w",ZIP_DEFLATED,compresslevel=6) as bundle:
        for item in sorted(folder.rglob("*")):
            if item.is_file():
                bundle.write(item,item.relative_to(folder).as_posix())
    packaged,original = Replay(staged),Replay(folder)
    try:
        assert packaged.rows==original.rows
        span = packaged.rows[-1]["time"]-packaged.rows[0]["time"]
        assert span >= .5 and rows>=2
        for i in range(rows):
            a,b = packaged.read(i),original.read(i)
            assert np.array_equal(a["bgr"],b["bgr"])
            assert a["depth"].dtype==np.float32 and np.array_equal(a["depth"],b["depth"],equal_nan=True)
            assert a["joints"] and a["sensors"] and np.isfinite(a["depth"]).any()
    finally:
        packaged.close()
        original.close()
    atomic_write(archive,staged.read_bytes())
    lab = win.show_tool("vision")
    def loaded():
        if lab.proc is None:
            raise RuntimeError(lab.measurements.toPlainText() or lab.status.text())
        return not lab.pending and lab.index>=0
    sample_button=next(b for b in lab.findChildren(W.QPushButton) if b.text()=="RGB-D 推块样例")
    sample_button.click()
    await_condition(loaded,"未读到仿真录像")
    lab.request_frame(rows-1)
    await_condition(lambda: loaded() and lab.index==rows-1,"无法跳转录像")
    assert json.loads(lab.result)["sensors"]["elbow_position"]["unit"] == "rad"
    lab.probe(.50,.50)
    await_condition(lambda: not lab.pending and "世界 XYZ" in lab.status.text(),"没有读到原始深度像素")
    lab.grab().save(str(evidence/"vision-replay.png"))
    with patch.object(W.QFileDialog,"getOpenFileName",
                      return_value=(str(ROOT/"assets/pocket3/intrinsics.json"),"")):
        lab.select_calibration()
    assert Path(lab.calibration).is_relative_to(project.root)
    lab.sample()
    await_condition(loaded,"实拍检测未返回",35)
    real_result = json.loads(lab.result)["result"]
    measured = [x for x in real_result["objects"] if x["fresh"]]
    assert len(measured)>=6 and "已定位" in real_result["pose"]
    lab.grab().save(str(evidence/"vision-pocket3.png"))
    lab.open_source("image",lab.source,"markers")
    await_condition(loaded,"桌码未识别")
    ids = json.loads(lab.result)["result"]["ids"]
    assert {7,8,9,10} <= set(ids)
    lab.custom = str(project.root/"vision/outline.py")
    lab.algorithm.addItem("测试处理器","custom")
    lab.open_source("video",str(folder/"video.avi"),"custom")
    await_condition(loaded,"自定义处理器未运行")
    assert json.loads(lab.result)["result"]["edge_pixels"]>100
    lab.toggle()
    await_condition(lambda: lab.index==rows-1 and not lab.playing,"视频未连续播放",30)
    lab.close()
    assert lab.proc is None
    # A script may be killed while its Python thread cannot run finally.
    # The host owns this recording and must still close a playable AVI.
    loop = project.root / "scripts" / "camera_cancel.py"
    loop.write_text("arm.start_recording(fps=8)\nprint('RECORDING_STARTED')\nwhile True:\n    pass\n",encoding="utf8")
    win.run_script(loop)
    await_condition(lambda: "RECORDING_STARTED" in win.console.toPlainText(),"无中止测试信号")
    QTest.qWait(500)
    win._transport("stop")
    assert not win.runner.active and win.session._recording is None
    interrupted = max((project.root/"runs/recordings").iterdir(),key=lambda p:p.stat().st_mtime_ns)
    recovered = Replay(interrupted)
    assert recovered.read(len(recovered.rows)-1)["bgr"].size
    recovered.close()
    win.close()
    return dict(recorded_frames=rows,max_clock_error_s=clock_error,vision_displacement_m=dist(measured_initial,measured_end),
                packaged_dataset="assets/replays/bench-push.zip",packaged_bytes=archive.stat().st_size,
                verified_rgb_depth_frames=rows,duration_s=span,one_click_rgbd=True,
                initial_error_m=initial_error,final_error_m=final_error,pocket3_ids=ids,
                pocket3_candidates=len(real_result["objects"]),pocket3_measured=len(measured),
                custom_processor_video=True, depth_probe=True, calibration_import=True,
                interrupted_movie_finalized=True,source_closed=True)


if __name__=="__main__":
    app = W.QApplication([])
    app.setQuitOnLastWindowClosed(False)
    with TemporaryDirectory() as temp:
        result = run(Path(temp))
    data = json.dumps(result,indent=2,ensure_ascii=False)
    (ROOT/"evidence/vision-lab.json").write_text(data+"\n",encoding="utf8")
    print(data)
