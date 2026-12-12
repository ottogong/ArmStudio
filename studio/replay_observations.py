"""读取与指定仿真日志指纹绑定的真实相机观测附件。"""
from bisect import bisect_right
import hashlib
import json
from math import isfinite
from pathlib import Path

from .project import local_file


def load_observations(path, cancelled=lambda: False):
    path=Path(path)
    folder=path.parent/"vision-frames"
    file=folder/"index.json"
    if not file.is_file():
        return None
    index=json.loads(file.read_text(encoding="utf8"))
    if index.get("log_file")!=path.name:
        return None
    digest=hashlib.sha256()
    with path.open("rb") as stream:
        for line in stream:
            if cancelled():
                raise InterruptedError()
            digest.update(line.replace(b"\r\n",b"\n"))
    if index.get("log_sha256_lf")!=digest.hexdigest():
        raise ValueError("相机帧索引与这份运行日志的指纹不同")
    frames=index["frames"]
    last=-float("inf")
    for item in frames:
        t=float(item["time"])
        if not isfinite(t) or t<=last:
            raise ValueError("相机帧时间无效")
        last=t
        img=(folder/item["color"]).resolve()
        if not img.is_relative_to(folder.resolve()) or not img.is_file():
            raise ValueError("缺少归档的相机图片")
        item["path"]=img
        if not isinstance(item.get("label", ""),str):
            raise ValueError("相机帧标签无效")
        item.setdefault("label","相机观测")
        center = item.get("center_xy_mm")
        if center is not None and (not isinstance(center,list) or len(center)!=2 or not all(isfinite(v) for v in center)):
            raise ValueError("相机测得的中心无效")
        error = item.get("target_error_mm")
        if error is not None and (not isfinite(error) or error<0):
            raise ValueError("相机测得的目标余差无效")
    if not frames or type(index["segment"]) is not int:
        raise ValueError("相机记录没有可显示的观测段")
    for event in index.get("events",[]):
        if not isfinite(event["time"]) or not isinstance(event["text"],str):
            raise ValueError("相机记录的脚本输出无效")
    index["directory"]=folder.resolve()
    return index


def _recorded_track(log, segment, ref, events, cancelled):
    root = log.parent
    if ref.get("root") == "experiment":
        if root.name != "runs" or not (root.parent/"manifest.json").is_file():
            raise ValueError("试次录像需要和实验清单一起打开")
        root = root.parent
    name = Path(ref["index"])
    if not name.parts or name.parts[0] != "recordings" or name.name != "frames.jsonl":
        raise ValueError("脚本录像应引用其 recordings 目录中的帧索引")
    index_path = local_file(root/"recordings", name.relative_to("recordings"))
    directory = index_path.parent
    local_file(directory, "video.avi")
    frames = []
    with index_path.open(encoding="utf8") as stream:
        for line in stream:
            if cancelled():
                raise InterruptedError()
            row = json.loads(line)
            if row.get("recording_id") != ref["recording_id"] or row["frame"] != len(frames):
                raise ValueError("相机采集标识或帧序号与运行记录不一致")
            stamp = float(row["time"])
            shape = (row["width"],row["height"])
            if not isfinite(stamp) or any(type(n) is not int or n <= 0 for n in shape):
                raise ValueError("相机采集的时间或像素尺寸无效")
            if not frames:
                size, camera = shape, row["name"]
                if abs(stamp-ref["t"]) > 1e-7:
                    raise ValueError("相机首帧与脚本开始录像的时刻不一致")
            elif stamp <= frames[-1]["time"] or size != shape or camera != row["name"]:
                raise ValueError("相机采集的时间顺序、相机名或分辨率不一致")
            frames.append(dict(frame=row["frame"], time=stamp, label=camera,
                               depth_file=row.get("depth_file"), K=row.get("K"),
                               T_world_camera=row.get("T_world_camera")))
    if not frames:
        raise ValueError("该次脚本录像尚无帧")
    return dict(segment=segment, recording_id=ref["recording_id"], label=camera,
                directory=directory, frames=frames, width=size[0], height=size[1], events=events)


def camera_tracks(path, replay, cancelled=lambda: False, *, segment=None, recording_id=None):
    """列出可读录像和单独附件的错误，运动记录仍可独立打开。"""
    path = Path(path)
    indices, errors = [], []
    for section in range(len(replay.segments)) if segment is None else (segment,):
        refs = replay.camera_recordings(section)
        if recording_id is not None:
            refs = [ref for ref in refs if ref.get("recording_id")==recording_id]
        if not refs:
            continue
        events = list(replay.script_output(section,cancelled))
        for ref in refs:
            try:
                indices.append(_recorded_track(path,section,ref,events,cancelled))
            except InterruptedError:
                raise
            except (OSError, ValueError, TypeError, KeyError) as exc:
                errors.append(f"第 {section+1} 段录像 · {exc}")
    if recording_id is None or recording_id == "legacy":
        try:
            index = load_observations(path,cancelled)
            if index is not None and (segment is None or index["segment"] == segment):
                if not 0 <= index["segment"] < len(replay.segments):
                    raise ValueError("相机记录引用的运动段不存在")
                indices.append(index)
        except InterruptedError:
            raise
        except (OSError, ValueError, TypeError, KeyError) as exc:
            errors.append(str(exc))
    return indices, errors


def latest(times, stamp):
    return bisect_right(times, stamp+1e-9)-1


def measurement_text(frame):
    center = frame.get("center_xy_mm")
    error = frame.get("target_error_mm")
    return (f"中心 ({center[0]:.1f}, {center[1]:.1f}) mm" if center is not None else "",
            f"余差 {error:.2f} mm" if error is not None else "")


def event_groups(index):
    events = {}
    for event in index.get("events", []):
        events.setdefault(float(event["time"]), []).append(event["text"])
    return tuple(sorted(events)), events


def depth_attachment(index):
    folder = index["directory"]
    name = index.get("depth_file")
    if not isinstance(name, str) or index.get("depth_unit") != "m":
        return None
    path = (folder / name).resolve()
    if not path.is_relative_to(folder) or not path.is_file():
        return None
    return path


class ObservationPixels:
    """读取一个观测段实际记录的 BGR 彩图和米制深度，close 释放深度归档。"""
    def __init__(self,index):
        import numpy as np
        self.shape = (index["height"], index["width"])
        self.folder = index["directory"]
        self.recorded = "recording_id" in index
        self.video = None
        self.next_frame = 0
        depth = depth_attachment(index)
        self.archive = np.load(depth,allow_pickle=False) if depth is not None else None

    def color(self,frame):
        import cv2 as cv
        import numpy as np
        if self.recorded:
            if self.video is None:
                self.video = cv.VideoCapture(str(local_file(self.folder,"video.avi")))
            pos = frame["frame"]
            if self.next_frame != pos and not self.video.set(cv.CAP_PROP_POS_FRAMES,pos):
                raise OSError(f"无法定位到相机第 {pos+1} 帧")
            okay, bgr = self.video.read()
            if not okay:
                self.next_frame = -1
                raise OSError(f"无法解码相机第 {pos+1} 帧")
            h, w = self.shape
            bgr = bgr[:h,:w].copy()
            self.next_frame = pos+1
        else:
            bgr = cv.imdecode(np.fromfile(frame["path"],dtype=np.uint8),cv.IMREAD_COLOR)
        if bgr is None or bgr.shape[:2] != self.shape:
            raise ValueError("归档相机彩图无法读取或尺寸不符")
        return bgr

    def depth(self,frame):
        if self.recorded and frame.get("depth_file"):
            import numpy as np
            d = np.load(local_file(self.folder,frame["depth_file"]),allow_pickle=False)
        elif self.archive is not None and frame.get("depth_key") is not None:
            d = self.archive[frame["depth_key"]]
        else:
            return None
        if d.shape!=self.shape or d.dtype.kind!="f":
            raise ValueError("归档深度图尺寸或数据类型无效")
        return d

    def close(self):
        if self.video is not None:
            self.video.release()
            self.video = None
        if self.archive is not None:
            self.archive.close()
            self.archive = None
