"""把脚本的 [i, j] 投影合成为透明图层。与原生碰撞网格、轨迹及仿真状态分离。"""
from math import degrees

import numpy as np
from PySide6 import QtCore as C, QtGui as G


BLOCK_RGB = {"R": (218, 55, 57), "G": (0, 145, 84), "B": (32, 104, 211)}
OVERLAP_RGB = (131, 53, 192)
OTHER_RGB = (8, 129, 151)


def grid_hits(layers, q):
    """最后绘制的格子优先。空白、越界或无效处不把原生选点拉到可达边缘。"""
    for layer in reversed(layers):
        if layer.kind == "grid":
            index = layer.nearest(q)
            if index is not None:
                yield layer, index


def grid_text(layers, q, names):
    rows = []
    for layer, (i, j) in grid_hits(layers, q):
        x, y = layer.xy[i, j]
        a, b = map(degrees, layer.point(i, j))
        ids = [f"{key} ({layer.angles[key]:.2f}°)" if key in layer.angles else key
               for key in layer.ids.get((i, j), ())]
        zones = [name for name, zone in layer.zones.items() if zone.mask[i, j]]
        rows.append(f"{layer.name} · 最近格点 grid[{i}][{j}]　{names[0]} {a:g}°　{names[1]} {b:g}°")
        rows.append(f"末端 XY ({x:.2f}, {y:.2f}) mm　方块 {'、'.join(ids) or '无'}"
                    + (f"　区域 {'、'.join(zones) or '无'}" if layer.zones else ""))
    return "\n".join(rows)


def _border(mask):
    padded = np.pad(mask, 1)
    interior = (padded[1:-1, :-2] & padded[1:-1, 2:] &
                padded[:-2, 1:-1] & padded[2:, 1:-1])
    return mask & ~interior


def _grid_image(layer):
    # rgba 按 grid[i][j] 着色。底层图像按像素 [行, 列] 排列，纵轴向下。
    w, h = layer.valid.shape
    image = G.QImage(w, h, G.QImage.Format_RGBA8888)
    image.fill(C.Qt.transparent)
    pixels = np.zeros((h, w, 4), dtype=np.uint8)
    rgba = pixels[::-1].transpose(1, 0, 2)

    def paint():
        # 整片合成，保留各区独立的透明度。仅清空临时像素，不改任何区域掩膜。
        source = G.QImage(pixels.data, w, h, 4*w, G.QImage.Format_RGBA8888)
        with G.QPainter(image) as painter:
            painter.drawImage(0, 0, source)
        pixels.fill(0)

    for zone in layer.zones.values():
        if zone.fill:
            rgba[zone.mask] = G.QColor.fromRgbF(*zone.rgb, zone.fill).getRgb()
            paint()

    # 全部填色后再描边；透明度 0 只留轮廓，白框在自由采样的白底上也要可见。
    rgba[_border(layer.valid)] = (98, 117, 139, 135)
    for zone in layer.zones.values():
        rgb = G.QColor.fromRgbF(*zone.rgb).darker(130).getRgb()[:3]
        if min(rgb) >= 183:
            rgb = (79, 105, 133)
        rgba[_border(zone.mask)] = (*rgb, 190)
    for (i, j), ids in layer.ids.items():
        if ids and layer.valid[i, j]:
            rgb = OVERLAP_RGB if len(ids) > 1 else BLOCK_RGB.get(ids[0][:1], OTHER_RGB)
            rgba[i, j] = (*rgb, 218)
    paint()
    return image


def _draw_marks(painter, layer, project):
    if not layer.points:
        return
    dense = len(layer.points) > 1000
    color = G.QColor.fromRgbF(*layer.rgb)
    if dense and layer.kind == "points":
        # visited 一类集合可能覆盖几万个格点。按像素合并，避免逐点构造 Qt 对象。
        w, h = painter.device().width(), painter.device().height()
        x, y = project(*np.asarray(layer.points).T)
        pixels = np.zeros((h, w, 4), dtype=np.uint8)
        indices = (y.clip(0, h-1).astype(int), x.clip(0, w-1).astype(int))
        pixels[indices] = (*color.getRgb()[:3], 195)
        painter.drawImage(0, 0, G.QImage(pixels.data, w, h, 4*w, G.QImage.Format_RGBA8888))
        return
    painter.setRenderHint(G.QPainter.Antialiasing, not dense)
    points = G.QPolygonF([C.QPointF(*project(*q)) for q in layer.points])
    path = layer.kind == "path" and points.size() > 1
    width = 2.4 if path else 5.
    # 深边让黄色、白色等浅色的自定义路线在碰撞图和空白背景上都可辨。
    for ink, size in ((G.QColor(28, 39, 55, 195), width + 2), (color, width)):
        pen = G.QPen(ink, size, C.Qt.SolidLine, C.Qt.RoundCap, C.Qt.BevelJoin)
        painter.setPen(pen)
        if path:
            painter.drawPolyline(points)
        else:
            painter.drawPoints(points)


def render_layers(layers, limits, w, h, blocked):
    """合成一次，游标与反馈更新直接复用。blocked 为原生采样映射到像素后的受阻掩膜。"""
    (x0, x1), (y0, y1) = limits
    sx, sy = w / (x1 - x0), h / (y1 - y0)

    def project(a, b):
        return (a-x0)*sx, (y1-b)*sy

    image = G.QImage(w, h, G.QImage.Format_RGBA8888)
    image.fill(C.Qt.transparent)
    painter = G.QPainter(image)
    try:
        # 先铺网格，再画脚本点和路线；原生轨迹和姿态标记会画在此图之上。
        for layer in layers:
            if layer.kind == "grid":
                a, b = np.deg2rad(layer.origin)
                da, db = np.deg2rad(layer.step)
                nx, ny = layer.valid.shape
                left, top = project(a-da/2, b+(ny-.5)*db)
                bounds = C.QRectF(left, top, nx*da*sx, ny*db*sy)
                source = _grid_image(layer)
                # 窄窗口可能有多个格点共用一个像素。缩小时按覆盖面积保留细线和零散点，
                # 放大时仍按格点画，绝不在相邻关节角之间插值。
                tw = max(1, round(min(nx, bounds.width())))
                th = max(1, round(min(ny, bounds.height())))
                if tw < nx or th < ny:
                    source = source.scaled(tw, th, C.Qt.IgnoreAspectRatio, C.Qt.SmoothTransformation)
                painter.drawImage(bounds, source)
        for layer in layers:
            if layer.kind != "grid":
                _draw_marks(painter, layer, project)
    finally:
        painter.end()
    if blocked is not None:
        # 交叠处透出底层的碰撞/越限色，防止误把方块投影解释为碰撞。
        pixels = np.frombuffer(image.bits(), dtype=np.uint8).reshape(h, w, 4)
        yy, xx = np.ogrid[:h, :w]
        pixels[blocked & ((xx + yy) % 8 < 3)] = 0
    return image
