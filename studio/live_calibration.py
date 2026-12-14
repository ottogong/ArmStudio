"""USB 棋盘标定工作进程。原图只用于标定，预览上的标记不会写入采样。"""
from datetime import datetime
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

import cv2 as cv
import numpy as np

from .calibration import calibration_arrays
from .guided_calibration import CaptureStatus, GuidedCalibration
from .vision_source import Input


def usb_devices():
    from cv2_enumerate_cameras import enumerate_cameras
    return [(int(d.index), d.name, (d.vid, d.pid) == (0x2ca3, 0x0023) and d.name == "OsmoPocket3")
            for d in enumerate_cameras(cv.CAP_DSHOW)]


def save_session(guide, root, mode):
    """完整的一组原图和内参一起落盘。旧标定与当前工程设置保持原样。"""
    if not guide.done:
        raise ValueError("还未收齐标定画面")
    data = guide.fit(mode)
    calibration_arrays(data)
    if len(data["holdout_per_view_rms_px"]) != len(data["holdout_images"]) or data["holdout_rms_px"] is None:
        raise ValueError("验证视角无法全部定位，请检查棋盘是否平整并重拍")
    raw = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8")
    root = Path(root)
    root.mkdir(exist_ok=True, parents=True)
    folder = root / datetime.now().strftime("calibration_%Y%m%d_%H%M%S_%f")
    with TemporaryDirectory(dir=root, prefix=".capture-") as temp:
        staging = Path(temp) / "session"
        staging.mkdir()
        for view, image in zip(guide.views, guide.frames, strict=True):
            ok, png = cv.imencode(".png", image, [cv.IMWRITE_PNG_COMPRESSION, 1])
            if not ok:
                raise OSError(f"无法保存 {view.name}")
            (staging / view.name).write_bytes(png)
        (staging / "intrinsics.json").write_bytes(raw)
        staging.rename(folder)
    return folder / "intrinsics.json", data


def preview(bgr, corners, target):
    h, w = bgr.shape[:2]
    scale = min(1., 1024 / w, 640 / h)
    small = cv.resize(bgr, None, fx=scale, fy=scale, interpolation=cv.INTER_AREA)
    # 青色圆点标记实测角点，黄色准星是下一张的建议中心。
    for pt in np.rint(corners * scale).astype(int):
        cv.circle(small, pt, 4, (52, 47, 15), -1, cv.LINE_AA)
        cv.circle(small, pt, 3, (180, 255, 67), -1, cv.LINE_AA)
    if target is not None:
        center = tuple(np.rint(np.array(target) * small.shape[1::-1]).astype(int))
        for color, width in (((36, 37, 49), 4), ((59, 215, 255), 2)):
            cv.circle(small, center, 21, color, width, cv.LINE_AA)
            cv.drawMarker(small, center, color, cv.MARKER_CROSS, 25, width, cv.LINE_AA)
    return small


def capture_worker(pipe, device, root):
    """每次请求返回一张最新预览，避免处理或窗口变慢时积压旧帧。"""
    guide = GuidedCalibration()
    index, name, _ = device
    source = None
    ready_at = 0.
    try:
        while True:
            command = pipe.recv()
            if command == "close":
                break
            try:
                if command == "fit":
                    if source is not None:
                        source.close()
                        source = None
                    w, h = guide.views[0].size
                    path, data = save_session(guide, root, f"{name} USB · {w}×{h}")
                    pipe.send(dict(path=path, result=data))
                    continue
                if command == "undo":
                    guide.undo()
                elif command == "reset":
                    guide.reset()
                elif command == "pause":
                    guide.interrupt()
                if command in ("pause", "undo", "reset"):
                    ready_at = 0.
                    pipe.send(dict(count=guide.count, instruction=guide.instruction))
                    continue
                if source is None:
                    if device not in usb_devices():
                        raise OSError("设备已变化，请检查连接后重试")
                    source = Input("usb", index)
                    # DirectShow 切到 1080p 时可能先送出带黑边的过渡帧。
                    source.read()
                    ready_at = monotonic() + .4
                bgr = source.read()["bgr"]
                now = monotonic()
                if now < ready_at and not guide.count:
                    pipe.send(dict(waiting=True))
                    continue
                if now < ready_at:
                    status = CaptureStatus("可以换位置", guide.instruction, np.empty((0, 2)), 0.,
                                           False, guide.count, False)
                else:
                    status = guide.process(bgr, now)
                if status.captured:
                    ready_at = monotonic() + .85
                frame = preview(bgr, status.corners, guide.target_xy)
                pipe.send(dict(status=status, frame=frame, size=bgr.shape[1::-1]))
            except (BrokenPipeError, EOFError):
                break
            except Exception as exc:
                guide.interrupt()
                if source is not None:
                    source.close()
                    source = None
                pipe.send(dict(error=str(exc), count=guide.count, instruction=guide.instruction))
    except (OSError, EOFError):
        pass
    finally:
        if source is not None:
            source.close()
        pipe.close()
