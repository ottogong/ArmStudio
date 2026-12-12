"""将归档作用点和世界力按指定尺倍投影到回放相机。"""
from dataclasses import dataclass
from math import hypot, isfinite

import numpy as np


@dataclass(frozen=True)
class ForceOverlay:
    target: str
    mm_per_n: float

    def __post_init__(self):
        if not self.target or not isfinite(self.mm_per_n) or not 0 < self.mm_per_n <= 1000:
            raise ValueError("请选择受力几何，并将比例设在 0 至 1000 mm/N 之间")


@dataclass(frozen=True)
class ForcePoint:
    other: str
    position: tuple
    force: tuple

    def end(self, scale):
        return tuple(x + f * scale * .001 for x, f in zip(self.position, self.force))


@dataclass
class ForceSample:
    points: list
    unknown: int = 0
    inactive: int = 0
    recorded: bool = True

    def status(self):
        if not self.recorded:
            return "缺少接触记录"
        parts = []
        if self.points:
            parts.append(f"{len(self.points)} 个受力点")
        if self.unknown:
            parts.append(f"{self.unknown} 点缺少力或位置")
        if self.inactive:
            parts.append(f"{self.inactive} 点约束未激活")
        return " · ".join(parts) or "所选几何无接触"


def _vec(value):
    return isinstance(value, (list, tuple)) and len(value) == 3 and all(
        type(v) in (int, float) and isfinite(v) for v in value)


def force_sample(row, target):
    rows = row.get("contacts")
    data = ForceSample([], recorded=isinstance(rows, list))
    if not data.recorded:
        return data
    for contact in rows:
        if not isinstance(contact, dict) or target not in (contact.get("a"), contact.get("b")):
            continue
        if contact.get("constraint_active") is False:
            data.inactive += 1
            continue
        position, force = contact.get("point_world_m"), contact.get("force_world_on_b_n")
        if contact.get("constraint_active") is not True or not _vec(force) or not _vec(position):
            data.unknown += 1
            continue
        on_b = contact["b"] == target
        data.points.append(ForcePoint(contact["a"] if on_b else contact["b"], tuple(position),
                                      tuple(force) if on_b else tuple(-v for v in force)))
    return data


def color_for(name):
    # 相互对夹的两块指垫有固定配色，其他接触几何的颜色也跨帧保持。
    if name == "left_pad":
        return "#29e1dc"
    if name == "right_pad":
        return "#ffb958"
    if name == "table":
        return "#d9ef6a"
    palette = ("#62d8ff", "#fda5dc", "#d0affa", "#fe9884", "#bce876")
    return palette[sum(name.encode("utf8")) % len(palette)]


def _arrow(p, start, end, color, size):
    from PySide6 import QtCore as C, QtGui as G
    dx, dy = end.x()-start.x(), end.y()-start.y()
    length = hypot(dx, dy)
    outline = G.QColor("#18252d")
    if length > .01:
        along = C.QPointF(dx/length, dy/length)
        side = C.QPointF(-along.y(), along.x())
        head = min(length * .55, size * 3.6)
        base = end - along * head
        p.setPen(G.QPen(outline, size*1.95))
        p.drawLine(start, end)
        p.setPen(G.QPen(color, size))
        p.drawLine(start, end)
        p.setPen(G.QPen(outline, size*.48))
        p.setBrush(color)
        p.drawPolygon(G.QPolygonF([end, base+side*(head*.52), base-side*(head*.52)]))
    p.setPen(G.QPen(outline, size*.64))
    p.setBrush(color)
    p.drawEllipse(start, size, size)


class ForcePainter:
    """使用与拾取完全相同的透视投影；箭头可穿透外观，尾部圆点是原始世界作用点。"""
    def __init__(self):
        from PySide6 import QtGui as G
        from .experiment_movie import _film_font
        self.app = G.QGuiApplication.instance() or G.QGuiApplication([])
        self.family = _film_font(self.app)
        self.camera = None

    def paint(self, rgb, engine, overlay, sample, clock, recorded):
        from PySide6 import QtCore as C, QtGui as G
        h, w = rgb.shape[:2]
        self.camera = engine.pick_frame(self.camera, False)
        image = G.QImage(rgb.data,w,h,rgb.strides[0],G.QImage.Format.Format_RGB888).copy()
        p = G.QPainter(image)
        p.setRenderHint(G.QPainter.RenderHint.Antialiasing)
        size = max(1.35, min(w/285, h/190, 3.1))
        by_other = {}
        for point in sample.points:
            by_other.setdefault(point.other, []).append(point.force)
            origin = self.camera.project(point.position)
            tip = self.camera.project(point.end(overlay.mm_per_n))
            if origin is None or tip is None:
                continue
            color = G.QColor(color_for(point.other))
            _arrow(p, C.QPointF(origin[0]*w,origin[1]*h), C.QPointF(tip[0]*w,tip[1]*h), color, size)
        font = G.QFont(self.family)
        px = max(10,min(17,round(min(w/36,h/22))))
        font.setPixelSize(px)
        p.setFont(font)
        metrics = p.fontMetrics()
        lines = [(f"{overlay.target} 受力   ·   世界坐标   ·   {overlay.mm_per_n:g} mm/N", "#f2f6fa"),
                 (f"力与姿态 {recorded:.3f} s   /   播放 {clock:.3f} s", "#cedbe5")]
        if by_other:
            for name, forces in sorted(by_other.items()):
                total = np.linalg.norm(np.sum(forces,axis=0))
                label = "已知点合力" if sample.unknown else "合力"
                lines.append((f"{name} → {overlay.target}   {len(forces)} 点   {label} {total:.3f} N", color_for(name)))
        if not by_other or sample.unknown or sample.inactive:
            lines.append((sample.status(), "#d8e2ea"))
        # 多对接触的小画幅仍留出装配区，全部逐点量可在回放面板查阅。
        row_height = int(px*1.4+.5)
        limit = max(3, int(h*.40 / row_height))
        if len(lines) > limit:
            lines = lines[:limit-1] + [(f"共 {len(by_other)} 组接触 · {sample.status()}", "#d8e2ea")]
        width = min(w-8, max(metrics.horizontalAdvance(t) for t,_ in lines)+18)
        box_height = row_height*len(lines)+8
        box = C.QRectF(w-width-4,4,width,box_height)
        p.setPen(C.Qt.PenStyle.NoPen)
        p.setBrush(G.QColor(20,32,40,223))
        p.drawRoundedRect(box,4,4)
        for k,(line,color) in enumerate(lines):
            p.setPen(G.QColor(color))
            label = metrics.elidedText(line,C.Qt.TextElideMode.ElideRight,max(1,int(width)-14))
            p.drawText(C.QPointF(box.left()+7,box.top()+4+px+k*row_height),label)
        p.end()
        return np.asarray(image.constBits()).reshape(h,image.bytesPerLine())[:,:w*3].reshape(h,w,3).copy()
