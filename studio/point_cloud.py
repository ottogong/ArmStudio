"""RGB-D 采样点带有原图像素索引。深度与 PLY 坐标均以米计。"""
from dataclasses import dataclass
from math import ceil, sqrt

import numpy as np

from .project import atomic_write
from .vision import deproject


@dataclass
class PointCloud:
    size: tuple
    stride: int
    pixels: np.ndarray
    rgb: np.ndarray
    camera: np.ndarray
    world: np.ndarray | None
    world_note: str

    @classmethod
    def from_frame(cls, frame):
        if frame.get("depth") is None:
            raise ValueError("本帧只有彩色图像，未采集深度。")
        if frame.get("depth_unit", "m") != "m":
            raise ValueError("需要以米记录的光轴深度。")
        depth = np.asarray(frame["depth"])
        bgr = np.asarray(frame.get("bgr"))
        if depth.ndim != 2 or depth.dtype.kind != "f" or bgr.dtype != np.uint8 or bgr.shape != (*depth.shape, 3):
            raise ValueError("需要同一帧、相同尺寸的 BGR 彩图与浮点深度图。")
        K = np.asarray(frame.get("K"), dtype=float)
        if (K.shape != (3, 3) or not np.isfinite(K).all() or min(K[0,0],K[1,1]) <= 0
                or not np.allclose(K[2], [0,0,1]) or abs(np.linalg.det(K)) < 1e-12):
            raise ValueError("缺少有效的相机内参 K，无法还原三维点。")
        h, w = depth.shape
        stride = max(1, ceil(sqrt(w*h / 80000)))
        while ceil(w/stride)*ceil(h/stride) > 80000:
            stride += 1
        z = depth[::stride, ::stride]
        j, i = np.nonzero(np.isfinite(z) & (z > 0))
        if not len(i):
            raise ValueError("采样位置没有正值、有限的深度。")
        x, y = i*stride, j*stride
        pixels = np.column_stack([x,y]).astype(np.int32)
        camera = deproject({"K": K, "T_world_camera": np.eye(4)}, pixels, z[j,i])
        world = None
        note = "本帧未记录有效的相机世界位姿。"
        try:
            T = np.asarray(frame.get("T_world_camera"), dtype=float)
        except (TypeError,ValueError,OverflowError):
            T = np.empty(0)
        if (T.shape == (4,4) and np.isfinite(T).all() and np.allclose(T[3], [0,0,0,1])
                and np.allclose(T[:3,:3].T @ T[:3,:3], np.eye(3), atol=1e-5)
                and np.isclose(np.linalg.det(T[:3,:3]), 1, atol=1e-5)):
            world = camera @ T[:3,:3].T + T[:3,3]
            note = ""
        return cls((w,h), stride, pixels, np.ascontiguousarray(bgr[y,x,::-1]), camera, world, note)

    def xyz(self, frame):
        if frame == "world" and self.world is not None:
            return self.world
        if frame == "camera":
            return self.camera
        raise ValueError("本帧没有所选坐标系。")

    def export(self, path, frame):
        xyz = self.xyz(frame)
        fields = [(axis,"<f4") for axis in ("x","y","z")]
        fields += [(channel,"u1") for channel in ("red","green","blue")]
        fields += [("pixel_u","<i4"), ("pixel_v","<i4")]
        values = np.empty(len(xyz), dtype=fields)
        for k, axis in enumerate(("x","y","z")):
            values[axis] = xyz[:,k]
        for k, channel in enumerate(("red","green","blue")):
            values[channel] = self.rgb[:,k]
        values["pixel_u"], values["pixel_v"] = self.pixels.T
        header = ["ply","format binary_little_endian 1.0","comment units meter",f"comment coordinate_frame {frame}",
                  f"comment source_pixel_stride {self.stride}", f"element vertex {len(xyz)}",
                  "property float x","property float y","property float z",
                  "property uchar red","property uchar green","property uchar blue",
                  "property int pixel_u","property int pixel_v","end_header"]
        atomic_write(path, ("\n".join(header)+"\n").encode("ascii") + values.tobytes())
