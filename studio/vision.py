"""CV 输入与实验记录。OpenCV 图像统一使用 uint8 BGR，距离单位 m。"""
from datetime import datetime
import json
from math import isfinite
from pathlib import Path
from uuid import uuid4

import cv2 as cv
import numpy as np


def bgr_image(image):
    array = np.asarray(image)
    if array.dtype != np.uint8 or array.ndim != 3 or array.shape[2] != 3 or min(array.shape[:2]) == 0:
        raise ValueError("需要非空的 uint8 BGR 三通道图像")
    return np.ascontiguousarray(array)


def read_image(path):
    image = cv.imdecode(np.fromfile(path, dtype=np.uint8), cv.IMREAD_COLOR)
    if image is None:
        raise ValueError(f"无法解码图像 {path}")
    return image


def save_image(path, bgr):
    from .project import atomic_write
    path = Path(path)
    ok, data = cv.imencode(path.suffix, bgr_image(bgr))
    if not ok:
        raise IOError(f"图像编码失败 {path.name}")
    atomic_write(path, data.tobytes())


class Recording:
    """按实际采集顺序写 MJPEG，并记录每帧的独立仿真时间/传感器/内外参。"""
    @classmethod
    def create(cls, parent, fps=15):
        if not isfinite(fps) or not 0 < fps <= 240:
            raise ValueError("录像播放帧率须在 (0, 240] 范围内")
        path = Path(parent) / (datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid4().hex[:8])
        path.mkdir(parents=True)
        return cls(path, fps)

    def __init__(self, path, fps):
        self.path, self.fps = path, fps
        self.identifier = uuid4().hex
        self.video = None
        self.log = (path / "frames.jsonl").open("x", encoding="utf8")
        self.count = 0
        self.shape = None
        self.name = None
        self.last_time = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def append(self, frame, sensors):
        if self.log.closed:
            raise RuntimeError("录像已结束")
        image = bgr_image(frame["bgr"])
        height, width = image.shape[:2]
        name, stamp = frame["name"], float(frame["time"])
        if not isfinite(stamp) or (self.last_time is not None and stamp < self.last_time):
            raise ValueError("录像时间须单调非减；重置仿真后请另开一段")
        if self.video is None:
            self.name, self.shape = name, (height, width)
            # MJPG 常把奇数尺寸裁掉，边缘补齐后在回放时按原始尺寸裁回。
            self.video = cv.VideoWriter(str(self.path/"video.avi"), cv.VideoWriter_fourcc(*"MJPG"),
                                        self.fps, (width + width%2, height + height%2))
            if not self.video.isOpened():
                self.video.release()
                self.video = None
                raise IOError(f"MJPG 编码器无法创建 {self.path/'video.avi'}")
        if image.shape[:2] != self.shape or name != self.name:
            raise ValueError("一段录像应使用同一相机与图像尺寸")
        meta = {k:v for k,v in frame.items() if k not in {"depth","bgr"}}
        meta.update(frame=self.count, width=width, height=height, fps=self.fps, sensors=sensors,
                    recording_id=self.identifier)
        depth = frame.get("depth")
        if depth is not None:
            if depth.shape != self.shape or depth.dtype != np.float32:
                raise ValueError("深度图须为同尺寸 float32 米制数据")
            meta["depth_file"] = f"depth/{self.count:06d}.npy"
        line = json.dumps(meta, allow_nan=False, ensure_ascii=False)
        if depth is not None:
            target = self.path / meta["depth_file"]
            target.parent.mkdir(exist_ok=True)
            np.save(target, depth, allow_pickle=False)
        padded = cv.copyMakeBorder(image, 0, height%2, 0, width%2, cv.BORDER_REPLICATE)
        self.video.write(padded)
        self.log.write(line+"\n")
        self.log.flush()
        self.count += 1
        self.last_time = stamp

    def close(self):
        if self.video is not None:
            self.video.release()
        self.log.close()


class Replay:
    """按帧读取采集目录或同一结构的 ZIP 包。压缩包中仅视频暂存到磁盘。"""
    def __init__(self, path):
        from tempfile import TemporaryDirectory
        from zipfile import ZipFile
        from shutil import copyfileobj
        self.path = Path(path).resolve()
        self.archive = self.temp = self.capture = None
        try:
            if self.path.is_file():
                self.archive = ZipFile(self.path)
                with self.archive.open("frames.jsonl") as index:
                    self.rows = [json.loads(line) for line in index if line.strip()]
                self.temp = TemporaryDirectory(prefix="armstudio-replay-")
                video = Path(self.temp.name)/"video.avi"
                with self.archive.open("video.avi") as src, video.open("wb") as dest:
                    copyfileobj(src,dest)
            else:
                index = self.path/"frames.jsonl"
                self.rows = [json.loads(s) for s in index.read_text(encoding="utf8").splitlines() if s]
                video = self.path/"video.avi"
            if not self.rows:
                raise ValueError("录像尚无帧记录")
            self.capture = cv.VideoCapture(str(video))
            if not self.capture.isOpened():
                raise IOError(f"无法打开 {video}")
        except BaseException:
            self.close()
            raise
        self.next_index = 0

    def read(self, index):
        if not 0 <= index < len(self.rows):
            raise IndexError(index)
        if self.next_index != index:
            if not self.capture.set(cv.CAP_PROP_POS_FRAMES, index):
                raise IOError(f"视频不支持定位帧 {index}")
        ok, image = self.capture.read()
        if not ok:
            raise IOError(f"无法解码帧 {index}")
        self.next_index = index + 1
        row = self.rows[index].copy()
        row["bgr"] = image[:row["height"], :row["width"]].copy()
        row["depth"] = None
        if row.get("depth_file"):
            if self.archive:
                with self.archive.open(row["depth_file"]) as source:
                    row["depth"] = np.load(source,allow_pickle=False)
            else:
                from .project import local_file
                row["depth"] = np.load(local_file(self.path, row["depth_file"]), allow_pickle=False)
        return row

    def close(self):
        if self.capture is not None:
            self.capture.release()
        if self.archive is not None:
            self.archive.close()
        if self.temp is not None:
            self.temp.cleanup()


def deproject(frame, pixels, depth_m):
    """将像素中心坐标和光轴深度还原为世界 XYZ，支持批量点。"""
    pts = np.asarray(pixels, dtype=np.float64).reshape(-1, 2)
    K = np.asarray(frame["K"], dtype=float)
    T = np.asarray(frame["T_world_camera"], dtype=float)
    rays = np.column_stack([pts, np.ones(len(pts))]) @ np.linalg.inv(K).T
    xyz = rays * np.broadcast_to(depth_m, (len(pts),))[:, None]
    return xyz @ T[:3,:3].T + T[:3,3]


def colored_tops(frame, low=(0, 70, 60), high=(30, 255, 255), top_z=.05,
                 tolerance=.003, min_pixels=30):
    """从 RGB-D 像素拟合有色物体的可见水平顶面。遮挡会影响中心估计。"""
    image = bgr_image(frame["bgr"])
    depth = frame.get("depth")
    if depth is None or depth.shape != image.shape[:2]:
        raise ValueError("顶面测量需要与 BGR 对齐的米制深度图")
    color = cv.inRange(cv.cvtColor(image, cv.COLOR_BGR2HSV), tuple(low), tuple(high))
    y, x = np.nonzero((color != 0) & np.isfinite(depth) & (depth > 0))
    xyz = deproject(frame, np.column_stack([x, y]), depth[y,x])
    keep = np.abs(xyz[:,2] - top_z) <= tolerance
    mask = np.zeros_like(color)
    mask[y[keep], x[keep]] = 255
    contours, _ = cv.findContours(mask, cv.RETR_EXTERNAL, cv.CHAIN_APPROX_SIMPLE)
    results = []
    for contour in contours:
        area = cv.contourArea(contour)
        if area < min_pixels:
            continue
        # 在水平平面拟合，避免斜视相机的透视畸变导致中心偏移。
        uv = contour.reshape(-1, 2)
        world = deproject(frame, uv, depth[uv[:,1], uv[:,0]])
        rect = cv.minAreaRect(np.ascontiguousarray(world[:,:2], dtype=np.float32))
        center = [*map(float,rect[0]), float(np.median(world[:,2]))]
        results.append(dict(world_m=center, sides_m=list(rect[1]), area_px=float(area),
                            outline_px=uv.tolist()))
    return sorted(results, key=lambda r: -r["area_px"])


def draw_tops(frame, objects):
    image = frame["bgr"].copy()
    for obj in objects:
        uv = np.array(obj["outline_px"], dtype=np.int32)
        cv.polylines(image, [uv], True, (80,255,70), 2)
        x,y,_ = obj["world_m"]
        cv.putText(image, f"{x*1000:.0f}, {y*1000:.0f} mm", tuple(uv[0]),
                   cv.FONT_HERSHEY_SIMPLEX,.5,(255,255,255),1,cv.LINE_AA)
    return image
