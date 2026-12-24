"""使用源帧时标处理历史录像或模拟的 BGR 帧，不打开采集设备。"""
from math import isfinite
from pathlib import Path


def video_frames(path):
    import cv2 as cv
    path = Path(path).resolve(strict=True)
    if not path.is_file() or path.suffix.lower() not in {".avi", ".mov", ".mkv", ".mp4"}:
        raise ValueError("请选择本地 AVI、MOV、MKV 或 MP4 文件")
    capture = cv.VideoCapture(str(path), cv.CAP_FFMPEG)
    try:
        fps = capture.get(cv.CAP_PROP_FPS)
        if not capture.isOpened() or not isfinite(fps) or fps <= 0:
            raise ValueError("无法打开视频或读取帧率")
        number = 0
        while True:
            ok, image = capture.read()
            if not ok:
                if not number:
                    raise ValueError("视频没有可读帧")
                break
            yield number / fps, image
            number += 1
    finally:
        capture.release()


def analyze(frames, detector, tracker):
    """按录像时间清洗。后续帧不得倒退，长空档须重建参考。"""
    from .receiver import measure, reset_reference
    last = None
    for number, (stamp, image) in enumerate(frames, 1):
        if not isfinite(stamp) or stamp < 0 or last is not None and stamp <= last:
            raise ValueError("输入帧需要递增的非负时间（秒）")
        if last is None:
            tracker.next_id = 1
        if last is None or stamp - last > 1.5:
            reset_reference(detector, tracker)
        last = stamp
        data = measure(detector, tracker, image, number, stamp)
        yield dict(data, video_s=stamp, frame=number)


def accepted(info, base_edge, ignore_before, calibrating):
    from ..desk_frame import DEFAULT_EDGE
    if not isfinite(info["stamp"]):
        raise ValueError("图像时标无效")
    if info["stamp"] < ignore_before or ("hue" in info) != calibrating:
        return False
    if not calibrating and info.get("base_edge", DEFAULT_EDGE) != base_edge:
        raise ValueError("画面与工程的底座方向不一致，请重新连接")
    return True


def freeze(host, rows, *, stamp, now, stale, offline, base_edge):
    from ..block_sync import apply_blocks
    if not offline and not 0 <= now-stamp <= stale:
        raise ValueError("画面已超时，请等待新画面。")
    return apply_blocks(host, rows, presented_edge=base_edge)
