"""从归档的三维采样重新渲染动画，每一帧使用明确的仿真时刻。"""
from dataclasses import dataclass
from math import ceil, isfinite
from pathlib import Path

import cv2 as cv

from .motion_replay import MotionReplay
from .experiment_movie import ExperimentComposer, ExperimentLayout
from .view_track import ViewTrack
from .replay_forces import ForceOverlay


@dataclass(frozen=True)
class ExportView:
    azimuth: float
    elevation: float
    distance: float
    center: tuple
    collision: bool = False
    axes: bool = True
    trail: bool = True


def frame_count(start, end, fps, speed):
    if not all(isfinite(x) for x in (start,end,speed)) or start>end:
        raise ValueError("动画的起止时间或倍速无效")
    if speed<=0 or not 1<=fps<=120:
        raise ValueError("需要正倍速，帧率范围为 1–120 fps")
    return 1 + ceil(max(0.,(end-start)*fps/speed - 1e-9))


@dataclass(frozen=True)
class Animation:
    segment: int
    start: float
    end: float
    fps: int
    speed: float
    width: int
    height: int
    interpolate: bool
    view: ExportView
    track: ViewTrack | None = None
    experiment: ExperimentLayout | None = None
    force_overlay: ForceOverlay | None = None

    def frames(self):
        if self.experiment is not None:
            if (self.width, self.height) not in ((960, 540), (1280, 720)):
                raise ValueError("实验记录影片支持 960 × 540 和 1280 × 720")
        elif not all(type(v) is int and 2<=v<=1024 and v%2==0 for v in (self.width,self.height)):
            raise ValueError("输出宽高须为 2–1024 之间的偶数")
        return frame_count(self.start,self.end,self.fps,self.speed)


def encode_frames(staged_path, settings, cancelled, progress, frame_at):
    codecs = {".avi":"MJPG", ".mp4":"mp4v"}
    suffix = Path(staged_path).suffix.lower()
    if suffix not in codecs:
        raise ValueError("请选择 MP4 或 AVI")
    total = settings.frames()
    codec = codecs[suffix]
    size = (settings.width,settings.height)
    writer = None
    try:
        writer = cv.VideoWriter(str(staged_path),cv.VideoWriter_fourcc(*codec),settings.fps,size)
        if not writer.isOpened():
            raise OSError(f"当前 OpenCV 编码器无法写入 {codec}；可选择其他格式重试")
        for i in range(total):
            if cancelled():
                raise InterruptedError("已取消动画导出")
            t = min(settings.end,settings.start+i*settings.speed/settings.fps)
            writer.write(frame_at(t))
            progress(i+1,total)
    finally:
        if writer is not None:
            writer.release()
    cap = cv.VideoCapture(str(staged_path))
    try:
        if not cap.isOpened() or round(cap.get(cv.CAP_PROP_FRAME_COUNT)) != total:
            raise OSError("输出视频帧数与请求不符")
        if total>1 and not cap.set(cv.CAP_PROP_POS_FRAMES,total-1):
            raise OSError("无法定位输出视频的末帧")
        ok, last = cap.read()
        if not ok or last.shape[:2] != (settings.height, settings.width):
            raise OSError("输出视频的末帧解码或尺寸核对失败")
    finally:
        cap.release()
    return total


def render_animation(log, staged_path, settings, cancelled, progress):
    """写入调用方独占的临时文件，全部帧可读后由调用方发布。"""
    replay = MotionReplay(log,cancelled=cancelled)
    composer = None
    try:
        replay.force_overlay = settings.force_overlay
        if settings.track is not None:
            settings.track.validate(replay,settings.segment)
        times = replay.times(settings.segment)
        if settings.start < times[0]-1e-8 or settings.end > times[-1]+1e-8:
            raise ValueError("导出区间超出所选记录段")
        size = (settings.width,settings.height)
        composer = ExperimentComposer(log,replay,settings,cancelled) if settings.experiment else None
        viewport = composer.viewport_size if composer else size
        def frame_at(t):
            cursor = replay.seek(settings.segment,t,settings.interpolate)
            view = settings.track.evaluate(replay,t,settings.view) if settings.track else settings.view
            rgb = replay.render(*viewport,view.azimuth,view.elevation,view.distance,view.center,
                                collision=view.collision,axes=view.axes,trail=view.trail)
            return composer.compose(rgb,t,cursor) if composer else cv.cvtColor(rgb,cv.COLOR_RGB2BGR)
        return encode_frames(staged_path,settings,cancelled,progress,frame_at)
    finally:
        if composer is not None:
            composer.close()
        replay.close()


def export_worker(log, staged_path, settings, cancel, pipe, renderer=render_animation):
    from time import monotonic
    last = 0.

    def report(current,total):
        nonlocal last
        now = monotonic()
        if current==total or now-last >= .12:
            pipe.send(("progress",current,total))
            last = now
    try:
        frames = renderer(log,staged_path,settings,cancel.is_set,report)
        pipe.send(("done",frames))
    except InterruptedError:
        pipe.send(("cancelled",))
    except Exception as exc:
        pipe.send(("error",str(exc)))
    finally:
        pipe.close()
