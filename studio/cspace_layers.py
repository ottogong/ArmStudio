"""脚本构型图层。保留 [i=J1][j=J2]，进程之间只传数值、编号和布尔掩码。"""
from collections.abc import Mapping
from dataclasses import dataclass, replace
from math import cos, degrees, floor, isfinite, radians, sin
from numbers import Integral, Real

import numpy as np


def _label(value, field="图层名称"):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} 必须为非空字符串")
    return str(value)


def _number(value, field):
    if isinstance(value, Real) and not isinstance(value, bool):
        try:
            if isfinite(value):
                return float(value)
        except OverflowError:
            pass
    raise ValueError(f"{field} 必须是有限实数")


def _pair(value, field):
    if not isinstance(value, (list, tuple, np.ndarray)) or np.shape(value) != (2,):
        raise ValueError(f"{field} 需要两个数")
    return tuple(_number(v, field) for v in value)


def _spec(origin, step):
    origin = _pair(origin, "origin")
    step = _pair((step, step) if isinstance(step, Real) else step, "step")
    if min(step) <= 0:
        raise ValueError("step 必须大于 0 度")
    return origin, step


def _pack_grid(grid, blocks):
    """在调用一侧解包脚本对象，不能把用户模块的 Cell 类发给桌面进程。"""
    try:
        n, m = len(grid), len(grid[0])
    except (TypeError, IndexError, KeyError):
        raise ValueError("grid 需要非空的二维数组") from None
    if not n or not m:
        raise ValueError("grid 需要非空的二维数组")
    if n*m > 1_000_000:
        raise ValueError("单个构型图层最多传入 1,000,000 个格点")
    xy = np.empty((n, m, 2), dtype=float)
    ids = {}
    written = 0
    for i, row in enumerate(grid):
        if i >= n:
            raise ValueError("grid 行数变化")
        if not hasattr(row, "__len__") or len(row) != m:
            raise ValueError(f"grid[{i}] 长度与第一行不符")
        # 每行一次写入 NumPy，原 Cell 引用仍由调用方持有。
        values = []
        for j, cell in enumerate(row):
            try:
                x, y = cell.x, cell.y
                if isinstance(x, (str, bool)) or isinstance(y, (str, bool)):
                    raise ValueError
                values.append(float(x))
                values.append(float(y))
            except (AttributeError, TypeError, ValueError, OverflowError):
                raise ValueError(f"grid[{i}][{j}] 需要数字 x、y（毫米）") from None
            names = getattr(cell, "ids", ())
            if not isinstance(names, (tuple, list)):
                raise ValueError(f"grid[{i}][{j}].ids 需要方块编号列表")
            if names:
                ids[i, j] = tuple(dict.fromkeys(_label(s, "方块编号") for s in names))
        if len(values) != m*2:
            raise ValueError(f"grid[{i}] 行长度变化")
        xy[i].reshape(-1)[:] = values
        written += 1
    if written != n:
        raise ValueError("grid 行数变化")
    if not np.isfinite(xy).all():
        raise ValueError("grid 中的 x、y 必须是有限实数")
    angles = {}
    if blocks is not None:
        if not isinstance(blocks, Mapping):
            raise ValueError("blocks 应为按方块编号查询的字典")
        for key, block in blocks.items():
            angles[_label(key, "方块编号")] = _number(getattr(block, "angle", None), "block.angle")
    return xy, ids, angles


def _pack_points(points):
    # Cell 下标与显式角度对可以混用。下标在持有最近网格的会话端换算。
    entries = []
    for p in points:
        if hasattr(p, "i") and hasattr(p, "j"):
            ij = p.i, p.j
            if any(not isinstance(k, Integral) or isinstance(k, bool) or k < 0 for k in ij):
                raise ValueError("Cell.i、Cell.j 应为非负整数")
            entries.append((True, int(p.i), int(p.j)))
        else:
            entries.append((False, *_pair(p, "关节角度 (°)")))
    return entries


class CspaceAPI:
    """会话与 F5 子进程共用的接口。_cspace 在本地调用或跨进程发送。"""

    def draw_cspace(self, name, grid, *, origin, step, blocks=None, zones=True, zone_fill=None):
        if not isinstance(zones, bool):
            raise ValueError("zones 应为 True 或 False")
        if zone_fill is not None:
            zone_fill = _number(zone_fill, "zone_fill")
            if not 0 <= zone_fill <= 1:
                raise ValueError("区域填充不透明度 zone_fill 必须在 0 到 1 之间")
        masks = self._cspace("grid", _label(name), *_spec(origin, step),
                             *_pack_grid(grid, blocks), zones, zone_fill)
        # 原对象只在用户进程中存在。成员关系可以重叠，空区也有名称。
        return {key: [grid[i][j] for i, j in zip(*mask.nonzero())] for key, mask in masks.items()}

    def draw_cspace_points(self, name, points, color="yellow", *, origin=None, step=None):
        return self._draw_series("points", name, points, color, origin, step)

    def draw_cspace_path(self, name, path, color="green", *, origin=None, step=None):
        return self._draw_series("path", name, path, color, origin, step)

    def _draw_series(self, kind, name, points, color, origin, step):
        from .viewport_rects import parse_color
        spec = None if origin is None and step is None else _spec(origin, step)
        return self._cspace(kind, _label(name), _pack_points(points), parse_color(color), spec)

    def clear_cspace(self, name=None):
        return self._cspace("clear", None if name is None else _label(name))


@dataclass(frozen=True)
class Zone:
    rgb: tuple
    mask: np.ndarray
    fill: float


@dataclass(frozen=True, eq=False)
class GridLayer:
    name: str
    origin: tuple
    step: tuple
    xy: np.ndarray
    ids: dict
    angles: dict
    project_zones: bool
    zone_fill: float | None
    valid: np.ndarray
    zones: dict
    limits: tuple
    kind = "grid"

    def point(self, i, j):
        # XML 的弧度限位可能和标称角度差几个末位。贴边时取模型精确限位。
        return tuple(max(lo, min(hi, radians(a + k*s)))
                     for k, a, s, (lo, hi) in zip((i, j), self.origin, self.step, self.limits))

    def nearest(self, q):
        if q is None:
            return None
        i, j = (floor((degrees(v) - a)/s + .5)
                for v, a, s in zip(q, self.origin, self.step))
        n, m = self.valid.shape
        if 0 <= i < n and 0 <= j < m and self.valid[i, j]:
            return i, j
        return None

    def project(self, engine):
        axes = []
        for n, a, s in zip(self.xy.shape[:2], self.origin, self.step):
            if not isfinite(a + (n-1)*s) or not isfinite(360/s):
                raise ValueError("构型网格角度或步长超出范围")
            axes.append(np.deg2rad(a + np.arange(n)*s))
        dead = engine.dead_zone
        limits = self.limits if dead is None else tuple(zip(dead.low[:2], dead.high[:2]))
        ok = [(q >= lo-1e-9) & (q <= hi+1e-9) for q, (lo, hi) in zip(axes, limits)]
        valid = ok[0][:, None] & ok[1][None, :]
        x, y = self.xy[:, :, 0], self.xy[:, :, 1]
        if dead is not None and dead.radius:
            valid &= np.hypot(x/1000-dead.center[0], y/1000-dead.center[1]) >= dead._inner
        zones = {}
        if self.project_zones:
            for key, rect in engine.viewport_rects.items():
                if not rect.zone:
                    continue
                # 逆旋转到矩形自己的坐标系，不把不可达的角点吸到关节边界。
                dx, dy = x-rect.center[0], y-rect.center[1]
                a = radians(rect.angle)
                c, s = cos(a), sin(a)
                inside = (np.abs(c*dx+s*dy) <= rect.size[0]/2 + 1e-9)
                inside &= np.abs(c*dy-s*dx) <= rect.size[1]/2 + 1e-9
                fill = rect.fill if self.zone_fill is None else self.zone_fill
                zones[key] = Zone(rect.rgb, inside & valid, fill)
        return replace(self, valid=valid, zones=zones)


@dataclass(frozen=True, eq=False)
class SeriesLayer:
    name: str
    kind: str
    points: tuple
    rgb: tuple


def _points(entries, spec, layers, limits):
    last = next((v for v in reversed(layers.values()) if v.kind == "grid"), None)
    for index, x, y in entries:
        if index:
            if spec is None:
                if last is None:
                    raise ValueError("传入 Cell 前请先 draw_cspace，或同时指定 origin 和 step")
                if x >= last.xy.shape[0] or y >= last.xy.shape[1]:
                    raise ValueError(f"格点 [{x}][{y}] 超出最近网格")
                origin, step = last.origin, last.step
            else:
                origin, step = spec
            x, y = origin[0]+x*step[0], origin[1]+y*step[1]
        q = radians(x), radians(y)
        if any(not lo-1e-9 <= v <= hi+1e-9 for v, (lo, hi) in zip(q, limits)):
            raise ValueError(f"构型 ({x:g}, {y:g}) 超出模型关节限位")
        yield tuple(max(lo, min(hi, v)) for v, (lo, hi) in zip(q, limits))


def update(session, kind, name, *args):
    from .configuration_space import default_axes
    layers = session.cspace_layers
    if kind == "clear":
        if name is None:
            layers.clear()
        else:
            layers.pop(name, None)
        return
    engine = session.engine
    names = default_axes(engine)
    if len(names) != 2:
        raise ValueError("当前模型没有可用于构型图的两根主动转轴")
    limits = tuple((engine._joints[n].minimum, engine._joints[n].maximum) for n in names)
    if kind == "grid":
        layer = GridLayer(name, *args, valid=None, zones={}, limits=limits).project(engine)
    elif kind in ("path", "points"):
        entries, rgb, spec = args
        layer = SeriesLayer(name, kind, tuple(_points(entries, spec, layers, limits)), rgb)
    else:
        raise ValueError("未知构型图层")
    # 校验成功才替换。重画后成为同类最上方的图层和 Cell 坐标参考。
    layers.pop(name, None)
    layers[name] = layer
    if kind == "grid":
        return {key: zone.mask.copy() for key, zone in layer.zones.items()}
