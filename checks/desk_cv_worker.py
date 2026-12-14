"""离线验证清洗、回放和工作进程。可传 --image 指定一张有四码和方块的实拍图。"""
import argparse
import base64
import json
from pathlib import Path
from queue import Queue
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep
from types import SimpleNamespace
from unittest.mock import patch

import cv2 as cv
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from studio.desk_cv import receiver
from studio.desk_cv.clean_blocks import BlockCleaner
from studio.desk_cv.tcp_input import TcpInput, encode_tcp


def cleaning():
    cleaner = BlockCleaner()
    for index, x in enumerate([10., 11.4, 11.7, 12.6, 13.8]):
        row = dict(id=1, color="G", fresh=True, raw_xytheta=[x, 100., index % 2 * 89.])
        rows = cleaner.update([row, row], index / 10, (12, 45) if not index else None)
        assert len(rows) == int(index >= 2)
    entry, = rows
    assert entry["samples"] == 5 and entry["used"] == 3
    np.testing.assert_allclose(entry["x_mm"], (11.4+11.7+12.6)/3)
    assert min(entry["theta_deg"], 90-entry["theta_deg"]) < 1.
    assert cleaner.tcp_history[0] == (0., (12., 45.))
    held, = cleaner.update([dict(row, schedule="WAIT")], .5)
    assert not held["fresh"] and held["samples"] == 5
    assert cleaner.update([], 5.)[0]["samples"] == 4
    assert not cleaner.update([], 5.41) and cleaner.tcp_history[0][0] == .5
    for i, x in enumerate([50, 50, 50, 80, 80, 80]):
        rows = cleaner.update([dict(row, raw_xytheta=[x, 100., 0])], 6+i*.1)
        if i >= 2:
            assert rows[0]["x_mm"] == (50 if i < 5 else 80)
            assert rows[0]["stable"] == (i in (2, 5))


def scheduling():
    fps = receiver.FrameRate()
    assert all(fps.tick(i/20) is None for i in range(20))
    assert fps.tick(1.) == 20 and fps.tick(3.) is None
    assert receiver.cv_backend(SimpleNamespace(gpu=False))["backend"] == "CPU"
    feedback = TcpInput()
    assert feedback.feed(encode_tcp(0., 0., 1.), now=1.05)
    assert not feedback.feed(encode_tcp(), now=1.1) and feedback.current(1.1) is None
    assert feedback.feed(encode_tcp(0., 0., 1.2), now=1.2)
    tracker = receiver.DeskTracker()
    blocks = [SimpleNamespace(center=np.array([i*50., 0.]), color="B") for i in range(8)]
    for key, track, _, label in tracker.schedule(blocks, None):
        assert label == "ALL"
        track.attempted_xy = track.coarse_xy.copy()
    labels = [j[3] for j in tracker.schedule(blocks, feedback.current(1.25))]
    assert labels.count("NEAR") == 2 and labels.count("ROUND") == 1 and labels.count("WAIT") == 5
    assert all(j[3] == "ALL" for j in tracker.schedule(blocks, feedback.current(1.51)))


def devices():
    # 与棋盘标定共用枚举结果。设备不唯一时不得回退到笔记本摄像头。
    webcam = (0, "Webcam", False)
    camera = (4, "OsmoPocket3", True)
    for choices in ([], [webcam], [camera, (5, camera[1], True)], [webcam, camera]):
        done = []
        with patch("studio.live_calibration.usb_devices", return_value=choices), \
                patch("studio.vision_source.Input") as source:
            source.return_value.cap.read.side_effect = OSError("模拟设备断开")
            receiver.read_usb([None], done)
            assert len(done) == 1
            if choices == [webcam, camera]:
                source.assert_called_once_with("usb", 4)
                source.return_value.close.assert_called_once()
            else:
                source.assert_not_called()


def demo(path):
    args = [sys.executable, "-B", "-u", "-m", "studio.desk_cv.receiver", "--demo"]
    if path:
        args += ["--image", str(path)]
    p = subprocess.run(args, cwd=ROOT, capture_output=True, timeout=25)
    result = json.loads(p.stdout)
    if not path and not receiver.DEMO_IMAGE.is_file():
        assert p.returncode and "error" in result
        print("No bundled photo, verified missing-photo response")
        return 0
    assert p.returncode == 0 and result["tags"] == [7, 8, 9, 10], result.get("error")
    assert 0 < len(result["rows"]) == result["measured"] <= result["candidates"]
    assert "cv_fps" not in result and all("samples" not in r for r in result["rows"])
    print(f"Single frame: {result['measured']} measured / {result['candidates']} candidates")
    return result["measured"]


def mock_camera(image, profile):
    """只在测试子进程里重复送帧，经过正式的命令解析、检测、清洗和编码。"""
    raw = receiver.read_image(image) if image else np.zeros((1080, 1920, 3), np.uint8)

    def replay(latest, done):
        while not done:
            latest[0] = (monotonic(), raw, 25.)
            sleep(.04)

    with patch.object(receiver, "read_usb", replay):
        receiver.main(["--usb", "--hue-profile", str(profile)])


def live(image, count, profile):
    command = [sys.executable, "-B", "-u", str(Path(__file__).resolve()), "--mock", str(profile)]
    if image:
        command += ["--image", str(image)]
    replies = Queue()
    with subprocess.Popen(command, cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as p:
        def drain():
            for line in p.stdout:
                replies.put(line)
            replies.put(None)

        def wait(predicate):
            end = monotonic()+15.
            while monotonic() < end:
                line = replies.get(timeout=15.)
                assert line, "工作进程意外停止"
                data = json.loads(line)
                assert "error" not in data, data.get("error")
                if predicate(data):
                    return data
            raise AssertionError("等待预期的测量结果超时")

        reader = Thread(target=drain, daemon=True)
        reader.start()
        try:
            result = wait(lambda d: d["cv_fps"] is not None and len(d["rows"]) == count)
            assert all(r["fresh"] and r["samples"] >= 3 for r in result["rows"])
            assert result["backend"] in {"CPU", "OpenCL"} and not result["dynamic"]
            assert result["fps"] == 25 and result["cv_fps"] > 0
            assert result["attempts"] == result["candidates"] and result["near"] == 0
            p.stdin.write(b"H\n")
            p.stdin.flush()
            assert "message" in wait(lambda d: "hue" in d)["hue"]
            profile.write_text("{}", encoding="utf8")
            p.stdin.write(b"P\nL\n")
            p.stdin.flush()
            reloaded = wait(lambda d: d.get("color_hint"))
            assert not reloaded["rows"] and reloaded["cv_fps"] is None
            full = wait(lambda d: "jpg" in d)
            jpg = np.frombuffer(base64.b64decode(full["jpg"]), np.uint8)
            assert cv.imdecode(jpg, 1).shape[:2] == (1080, 1920)
            p.stdin.close()
            assert p.wait(timeout=6) == 0
        finally:
            if p.poll() is None:
                p.kill()
            reader.join(3.)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", type=Path)
    parser.add_argument("--mock", type=Path, help=argparse.SUPPRESS)
    opts = parser.parse_args()
    image = opts.image.resolve() if opts.image else None
    if opts.mock:
        mock_camera(image, opts.mock)
    else:
        cleaning()
        scheduling()
        devices()
        measured = demo(image)
        with TemporaryDirectory() as tmp:
            live(image or (receiver.DEMO_IMAGE if measured else None), measured, Path(tmp)/"hues.json")
        print("Cleaner / target priority / CV FPS / hue reload / preview / shutdown OK")
