"""Only the viewport gets this layer. Sensor and script renders remain clean."""
from math import hypot

import numpy as np
from PySide6 import QtCore as C, QtGui as G

from .gamepad_forecast import HORIZON, Prediction, forecast
from .viewport_ghosts import GhostGeometry

COLORS = {"ok": "#56e18d", "near": "#ffd053", "blocked": "#ff695b", "invalid": "#ff695b"}
BLUE = "#8cc9ff"
INK = "#142234"


def predict(jog, arm, joints, *, known=None) -> Prediction:
    """Project a held command in simulation seconds. Never poll or send commands."""
    return forecast(jog,arm,joints,known=known)


class GhostModel(GhostGeometry):
    """Keep the drag preview's QColor interface."""
    def append(self, scene, opt, targets, color):
        return super().append(scene, opt, targets, (*G.QColor(color).getRgbF()[:3], .38))


class Overlay:
    def __init__(self, painter, frame, size):
        self.p, self.frame = painter, frame
        self.width, self.height = size.width(), size.height()
        painter.setRenderHint(G.QPainter.RenderHint.Antialiasing)
        self.bottom = self.height - 9

    def point(self, point):
        uv = self.frame.project(point)
        if uv is not None:
            return C.QPointF(uv[0]*self.width, uv[1]*self.height)

    def curve(self, points, color, width=2, dotted=False):
        if len(points) < 2:
            return
        f = self.frame
        offset = np.asarray(points)-f.eye
        depth = offset @ f.forward
        good = depth >= f.near
        scale = f.near/np.maximum(f.near, depth)
        x = (.5+((offset @ f.right)*scale-f.center)/(2*f.left_right))*self.width
        y = (f.top-(offset @ f.up)*scale)/(f.top-f.bottom)*self.height
        pen = G.QPen(G.QColor(color), width)
        if dotted:
            pen.setDashPattern([5., 4.])
        visible = np.flatnonzero(good)
        spans = np.split(visible, np.flatnonzero(np.diff(visible) != 1)+1)
        for section in spans:
            if len(section) < 2:
                continue
            line = G.QPolygonF([C.QPointF(x[i],y[i]) for i in section])
            outline = G.QPen(G.QColor(INK), width+2)
            if dotted:
                outline.setColor(G.QColor(15,29,44,104))
                outline.setDashPattern([v*width/(width+2) for v in pen.dashPattern()])
            self.p.setPen(outline)
            self.p.drawPolyline(line)
            self.p.setPen(pen)
            self.p.drawPolyline(line)

    def marker(self, point, color, style, r=7.):
        c = self.point(point)
        if c is None:
            return
        p = self.p
        p.setBrush(C.Qt.BrushStyle.NoBrush)
        for ink, width in ((INK, 4.), (color, 2.)):
            p.setPen(G.QPen(G.QColor(ink), width))
            if style in ("grab", "target"):
                p.drawEllipse(c, r, r)
            if style == "grab":
                p.drawEllipse(c, 1.5, 1.5)
            elif style == "target":
                for offset in (C.QPointF(r+3, 0), C.QPointF(0, r+3)):
                    p.drawLine(c-offset, c+offset)
            elif style == "reject":
                for offset in (C.QPointF(r, r), C.QPointF(-r, r)):
                    p.drawLine(c-offset, c+offset)
            elif style == "encoder":
                p.drawRect(C.QRectF(c.x()-r,c.y()-r,r*2,r*2))

    def arrow(self, points, color):
        end = self.point(points[-1])
        if end is None:
            return
        for pt in reversed(points[:-1]):
            a = self.point(pt)
            if a is None:
                return
            v = end-a
            norm = hypot(v.x(), v.y())
            if norm >= 4:
                v /= norm
                perp = C.QPointF(-v.y(), v.x())
                self.p.setPen(G.QPen(G.QColor(INK), 1.5))
                self.p.setBrush(G.QColor(color))
                self.p.drawPolygon(G.QPolygonF([end+v*2, end-v*9+perp*5, end-v*9-perp*5]))
                return

    def label(self, text, color):
        p = self.p
        font = p.font()
        font.setPixelSize(12)
        p.setFont(font)
        width = min(self.width-24, p.fontMetrics().horizontalAdvance(text)+16)
        if width < 20 or self.bottom < 42:
            return
        text = p.fontMetrics().elidedText(text, C.Qt.TextElideMode.ElideRight, width-13)
        rect = C.QRect(self.width-10-width, self.bottom-23, width, 23)
        p.fillRect(rect, G.QColor(19,26,37,222))
        p.fillRect(rect.left(),rect.top(),3,23,G.QColor(color))
        p.setPen(G.QColor("#ffffff"))
        p.drawText(rect.adjusted(9,0,0,0), C.Qt.AlignmentFlag.AlignVCenter, text)
        self.bottom -= 25

    def forecast(self, prediction):
        f = prediction
        color = COLORS["near"] if f.limited else BLUE
        separated = f.limited and len(f.request)>1 and np.linalg.norm(f.request[-1]-f.path[-1])>1e-6
        if separated:
            self.curve(f.request,"#ffffff",2,dotted=True)
            self.arrow(f.request,"#ffffff")
        self.curve(f.path, color, 2.5)
        self.marker(f.target, color, "target", 5)
        self.arrow(f.path, color)
        if f.contact:
            self.marker(f.contact["pos"],COLORS["blocked"],"reject",9)
            self.label(f.warning(),COLORS["blocked"])
        if f.notes:
            self.label("  ·  ".join(f.notes),COLORS["near"])
        if f.direction:
            legend = "白虚线  请求" if separated else "死区后输入"
            self.label(f"{legend}  {f.direction}","#ffffff" if separated else color)
            delta = (f.path[-1]-f.target)*1000
            shift = "  ".join(f"{v:+.1f}" for v in delta)
            self.label(f"目标 {HORIZON:g} s  ΔXYZ  {shift} mm",color)
        else:
            self.label("目标  " + "  ".join(f"{v*1000:.1f}" for v in f.target) + "  mm", color)
