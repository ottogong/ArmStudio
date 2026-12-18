"""世界 XY 平面上的临时矩形。只向视口的 MjvScene 添加装饰几何。"""
from dataclasses import dataclass
from functools import cached_property
from math import cos, isfinite, radians, sin
from numbers import Real

import mujoco as mj
import numpy as np


COLORS = {
    "white": (1., 1., 1.), "yellow": (1., .80, .10),
    "red": (1., .13, .10), "green": (.04, .93, .34), "blue": (.08, .44, 1.),
    "cyan": (.04, .90, 1.), "orange": (1., .43, .05), "magenta": (.98, .16, .80),
}


def rect_name(name):
    if not isinstance(name, str) or not name.strip():
        raise ValueError("矩形名称必须是非空字符串")
    return name


def _number(value, field):
    if isinstance(value, Real) and not isinstance(value, bool):
        try:
            value = float(value)
            if isfinite(value) and abs(value) < mj.mjMAXVAL:
                return value
        except OverflowError:
            pass
    raise ValueError(f"{field} 必须是仿真范围内的有限实数")


def _vector(value, n, field):
    if not isinstance(value, (tuple, list, np.ndarray)) or np.shape(value) != (n,):
        raise ValueError(f"{field} 需要 {n} 个数")
    return tuple(_number(x, field) for x in value)


def parse_color(color):
    if isinstance(color, str):
        rgb = COLORS.get(color.strip().lower())
        if rgb is None:
            raise ValueError("可用颜色为 " + ", ".join(COLORS) + "，也可传入 RGB 三元组")
        return rgb
    rgb = _vector(color, 3, "color")
    if not all(0 <= c <= 1 for c in rgb):
        raise ValueError("RGB 分量必须在 0 到 1 之间")
    return rgb


@dataclass(frozen=True)
class Rect:
    center: tuple
    size: tuple
    rgb: tuple
    angle: float
    z: float
    fill: float
    width: float

    @classmethod
    def make(cls, center, size, color, angle, z, fill, width):
        center = _vector(center, 2, "center")
        size = _vector(size, 2, "size")
        width = _number(width, "width")
        if min(size) <= 0 or width <= 0:
            raise ValueError("矩形宽高和线宽必须大于 0 毫米")
        rgb = parse_color(color)
        fill = _number(fill, "fill")
        if not 0 <= fill <= 1:
            raise ValueError("填充不透明度 fill 必须在 0 到 1 之间")
        return cls(center, size, rgb, _number(angle, "angle") % 360,
                   _number(z, "z"), fill, width)

    @cached_property
    def boxes(self):
        # 边框向内画，最外缘就是用户指定的边界。略高于桌面网格，避免共面闪烁。
        x, y = self.center
        w, h = self.size
        t = self.width
        a = radians(self.angle)
        c, s = cos(a), sin(a)
        matrix = np.array([c, -s, 0, s, c, 0, 0, 0, 1.])

        def box(dx, dy, sx, sy, alpha=1.):
            pos = np.array([x + c*dx - s*dy, y + s*dx + c*dy, self.z + .3]) / 1000
            half = np.array([sx, sy, .10]) / 2000
            return half, pos, matrix, np.array((*self.rgb, alpha), np.float32)

        if min(w, h) <= 2*t:
            return [box(0, 0, w, h)]
        parts = []
        for sign in (-1, 1):
            parts.append(box(0, sign*(h-t)/2, w, t))
            parts.append(box(sign*(w-t)/2, 0, t, h-2*t))
        if self.fill:
            parts.append(box(0, 0, w-2*t, h-2*t, self.fill))
        return parts

    def draw(self, scene):
        if scene.ngeom + len(self.boxes) > scene.maxgeom:
            return
        for args in self.boxes:
            geom = scene.geoms[scene.ngeom]
            mj.mjv_initGeom(geom, mj.mjtGeom.mjGEOM_BOX, *args)
            geom.category = mj.mjtCatBit.mjCAT_DECOR
            geom.castshadow = 0
            geom.emission, geom.specular = .38, 0.
            scene.ngeom += 1
