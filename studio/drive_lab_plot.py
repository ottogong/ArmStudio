"""Interactive plot for uniformly sampled drive traces and spectra."""
from bisect import bisect_left, bisect_right
from math import ceil

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W


def _visible(values, first, end, pixels):
    """Keep both extrema of a narrow spike even when zoomed all the way out."""
    stride = max(1, ceil((end-first)/pixels))
    if stride < 3:
        yield from range(first, end)
        return
    yield first
    for start in range(first, end, stride):
        bucket = range(start, min(end, start+stride))
        low = min(bucket, key=values.__getitem__)
        high = max(bucket, key=values.__getitem__)
        yield from sorted((low, high))
    yield end-1


class Plot(W.QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(290, 218)
        self.setMouseTracking(True)
        self.setCursor(C.Qt.CrossCursor)
        self.series = []
        self.area = C.QRectF()
        self.empty = ""
        self.cursor_x = self.anchor = None
        self.span = None
        self.cached = None

    def set_data(self, x, unit, series, *, spectrum=False, marker=None, reset=True):
        self.x, self.unit, self.series = x, unit, series
        self.xunit = "Hz" if spectrum else "s"
        self.marker = marker
        if reset:
            self.span = self.anchor = self.cursor_x = None
        self.cached = None
        self.update()

    def mouseDoubleClickEvent(self, event):
        if event.button() == C.Qt.LeftButton:
            self.span = self.anchor = None
            self.update()

    def mousePressEvent(self, event):
        if event.button() == C.Qt.LeftButton and self.area.contains(event.position()):
            self.anchor = event.position().x()

    def mouseMoveEvent(self, event):
        self.cursor_x = event.position().x()
        self.update()

    def _value(self, pixel):
        return self.low + max(0., min(1., (pixel-self.area.left())/self.area.width()))*(self.high-self.low)

    def mouseReleaseEvent(self, event):
        if self.anchor is not None and event.button() == C.Qt.LeftButton:
            x = event.position().x()
            if abs(self.anchor-x) >= 10:
                start, end = sorted((self._value(x), self._value(self.anchor)))
                if bisect_right(self.x, end)-bisect_left(self.x, start) >= 2:
                    self.span = start, end
            self.anchor = None
            self.update()

    def leaveEvent(self, event):
        self.cursor_x = None
        self.update()

    def _paths(self):
        first = bisect_left(self.x, self.low)
        end = bisect_right(self.x, self.high)
        key = (first, end, self.low, self.high, self.area)
        if self.cached and self.cached[0] == key:
            return self.cached[1:]
        floor = min(min(values[first:end]) for _, values, _ in self.series)
        top = max(max(values[first:end]) for _, values, _ in self.series)
        padding = (top-floor)*.08 or max(abs(top)*.08, 1e-8)
        floor, top = floor-padding, top+padding
        scale = self.area.height()/(top-floor)
        paths = []
        for _, values, _ in self.series:
            path = G.QPainterPath()
            for i in _visible(values, first, end, int(self.area.width())):
                x, y = self._pixel(self.x[i]), self.area.bottom()-(values[i]-floor)*scale
                if path.elementCount():
                    path.lineTo(x, y)
                else:
                    path.moveTo(x, y)
            paths.append(path)
        self.cached = key, floor, top, paths
        return floor, top, paths

    def _pixel(self, value):
        return self.area.left() + self.area.width()*(value-self.low)/(self.high-self.low)

    def paintEvent(self, event):
        with G.QPainter(self) as p:
            colors = self.colors
            p.fillRect(self.rect(), colors["surface"])
            p.setPen(G.QColor(colors["muted"]))
            if not self.series or len(self.x) < 2:
                p.drawText(self.rect().adjusted(22, 8, -22, -8), C.Qt.AlignCenter | C.Qt.TextWordWrap, self.empty)
                self.area = C.QRectF()
                return
            self.low, self.high = self.span or (self.x[0], self.x[-1])
            index = None
            if self.cursor_x is not None and self.area.width() > 0:
                value = self._value(self.cursor_x)
                index = min(len(self.x)-1, bisect_left(self.x, value))
                if index and value-self.x[index-1] < self.x[index]-value:
                    index -= 1

            fm = p.fontMetrics()
            line = fm.height()+4
            left = fm.horizontalAdvance("-0.000123")+12
            y = line
            x = 10
            # Reserve space for live values to keep the plot steady on mouse moves.
            for name, values, color in self.series:
                width = fm.horizontalAdvance(name+"  -0.000123")+22
                if x > 10 and x+width > self.width():
                    y += line
                    x = 10
                p.fillRect(x, y-fm.ascent()+2, 9, 9, G.QColor(color))
                p.setPen(G.QColor(colors["foreground"]))
                p.drawText(x+14, y, name + (f"  {values[index]:.4g}" if index is not None else ""))
                x += width
            y += line
            p.setPen(G.QColor(colors["muted"]))
            p.drawText(10, y, self.unit)
            self.area = C.QRectF(left, y+8, self.width()-left-29, max(24, self.height()-y-line-21))
            floor, top, paths = self._paths()
            a = self.area
            steps = max(1, min(5, int(a.height()/line)))
            for i in range(steps+1):
                y = round(a.top()+a.height()*i/steps)
                p.setPen(G.QColor(colors["border"]))
                p.drawLine(left, y, int(a.right()), y)
                p.setPen(G.QColor(colors["muted"]))
                p.drawText(C.QRect(0, y-line//2, left-7, line), C.Qt.AlignRight | C.Qt.AlignVCenter,
                           f"{top-(top-floor)*i/steps:.3g}")
            steps = max(2, min(8, int(a.width()/78)))
            for i in range(steps+1):
                x = round(a.left()+a.width()*i/steps)
                p.drawText(C.QRectF(x-45, a.bottom()+3, 90, line), C.Qt.AlignCenter,
                           f"{self.low+(self.high-self.low)*i/steps:.4g}")
            if self.marker is not None and self.low <= self.marker <= self.high:
                x = round(self._pixel(self.marker))
                p.setPen(G.QPen(G.QColor(colors["muted"]), 1, C.Qt.DotLine))
                p.drawLine(x, int(a.top()), x, int(a.bottom()))
            p.setRenderHint(G.QPainter.Antialiasing)
            for j, ((_, _, color), path) in enumerate(zip(self.series, paths)):
                p.setPen(G.QPen(G.QColor(color), 1.65 if j else 1.15, C.Qt.SolidLine if j else C.Qt.DashLine))
                p.drawPath(path)
            p.setPen(G.QColor(colors["foreground"]))
            text = self.xunit
            if index is not None:
                x = self._pixel(self.x[index])
                p.drawLine(C.QPointF(x, a.top()), C.QPointF(x, a.bottom()))
                text = f"{self.x[index]:.6g} {text}"
                if self.anchor is not None:
                    tint = G.QColor(colors["accent"])
                    tint.setAlpha(45)
                    p.fillRect(C.QRectF(self.anchor, a.top(), self.cursor_x-self.anchor, a.height()).normalized(), tint)
            p.drawText(self.width()-fm.horizontalAdvance(text)-12, int(a.top())-8, text)
