"""不加载 Qt、不连接设备，检查示教、点动、JSONL 和录像复用。"""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import cv2 as cv
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from studio.example_workspace import copy_template
from studio.headless import open_project
from studio.gamepad import Binding, Jog, PadState
from studio.jog_commands import filtered_axes, joint_target
from studio.record_metadata import events
from studio.teaching import FrameHistory, export, fit, replay
from studio.desk_cv.offline import analyze, video_frames
from studio.desk_cv.receiver import DeskTracker, UsbDetector, DeskMarkers, DEMO_IMAGE, CALIBRATION
from studio.vision import read_image


def motion(temp):
    assert filtered_axes({"LX":-.6}, ["LX","LY"], .2)["LY"] == 0
    assert joint_target(dict(value=1., target=1., maximum=1.1, minimum=0), False, 1, 2, 1) == 1.1
    project = copy_template(ROOT/"examples/V2_J1_J2", temp/"arm")
    with open_project(project.root) as arm:
        log = arm.teach.start()
        jog = Jog(arm)
        jog.arm([Binding("LX", "J1", .8)], .1)
        jog.poll(PadState())
        for _ in range(40):
            arm.advance(10)
            jog.poll(PadState({"LX":.6}, True))
        jog.poll(PadState({"LX":float("nan")}, True))
        assert jog.phase == "off"
        arm.advance(5)
        arm.teach.stop()
        rows = list(events(log))
        assert rows[0].pop("metadata")["source"] == "teach"
        legacy = log.with_name("legacy.jsonl")
        legacy.write_text("\n".join(json.dumps(row) for row in rows), encoding="utf8")
        preview = fit(arm, log)
        assert fit(arm, legacy).signature == preview.signature
        history = FrameHistory()
        history.set(1, {"t":.3})
        history.reset()
        assert history.move(False) == 1 and history.changes[1]["t"] == .3
        assert export(arm, preview.plan).is_file()
        arm.reset()
        replay(arm, preview.plan)
        assert arm.clock > 0
        print("teach", len(rows), len(preview.keys), arm.clock)


def video(temp):
    path = temp/"desk.avi"
    writer = cv.VideoWriter(str(path), cv.VideoWriter_fourcc(*"MJPG"), 10., (1920,1080))
    assert writer.isOpened()
    try:
        source = read_image(DEMO_IMAGE) if DEMO_IMAGE.exists() else np.zeros((1080,1920,3),np.uint8)
        for _ in range(4):
            writer.write(source)
    finally:
        writer.release()
    detector, tracker = UsbDetector(pose_interval=1, calibration_file=CALIBRATION), DeskTracker()
    detector.markers = DeskMarkers(detector.markers)
    detector.tracker = tracker
    frames = list(video_frames(path))
    a = list(analyze(frames, detector, tracker))
    b = list(analyze(video_frames(path), detector, tracker))
    assert a[-1]["video_s"] == .3 and a[-1]["frame"] == 4
    assert [item["rows"] for item in a] == [item["rows"] for item in b]
    if DEMO_IMAGE.exists():
        assert a[-1]["rows"]
    print("offline video", a[-1]["pose"], len(a[-1]["rows"]))


if __name__ == "__main__":
    with TemporaryDirectory() as folder:
        motion(Path(folder))
        video(Path(folder))
    assert "PySide6" not in sys.modules
