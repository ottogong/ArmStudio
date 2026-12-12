"""两份运行的相对时间曲线。选点只索引输入，绘图抽稀只作用于屏幕。"""
from bisect import bisect_left
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W


class ComparisonPlot(W.QWidget):
    selected = C.Signal(int)
    colors = ("#0f62fe", "#ba4e00", "#198038")

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(280, 145)
        self.setSizePolicy(W.QSizePolicy.Policy.Expanding, W.QSizePolicy.Policy.Expanding)
        self.setFocusPolicy(C.Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName("对照曲线，左右方向键查看相邻时刻")
        self.result = None
        self.times = []
        self.index = 0
        self.mode = "feedback"
        self.discrete = False
        self.background = None

    def display(self, result, mode, *, discrete=False):
        # Single-run panels only provide points and unit. The caller owns the
        # signal semantics, including whether interpolation is meaningful.
        self.result, self.mode = result, mode
        self.discrete = discrete
        self.times = [p["t"] for p in result.points] if result else []
        self.index = min(self.index, max(0, len(self.times)-1))
        self.background = None
        self.update()

    def select(self, index):
        self.index = index
        self.update()

    def plot_rect(self):
        return C.QRectF(64, 28, self.width()-87, self.height()-63)

    def keyPressEvent(self, event):
        step = {C.Qt.Key.Key_Left: -1, C.Qt.Key.Key_Right: 1}.get(event.key())
        if step and self.times:
            self.selected.emit(max(0, min(len(self.times)-1, self.index+step)))
        else:
            super().keyPressEvent(event)

    def mousePressEvent(self, event):
        rect = self.plot_rect()
        if event.button() != C.Qt.MouseButton.LeftButton or not self.times or not rect.contains(event.position()):
            return super().mousePressEvent(event)
        t = self.times[0] + (event.position().x()-rect.left()) / rect.width() * (self.times[-1]-self.times[0])
        i = min(bisect_left(self.times, t), len(self.times)-1)
        if i and t-self.times[i-1] <= self.times[i]-t:
            i -= 1
        self.selected.emit(i)

    def resizeEvent(self, event):
        self.background = None
        super().resizeEvent(event)

    def _x(self, t):
        r = self.plot_rect()
        return r.left() + r.width()*(t-self.times[0])/max(1e-12, self.times[-1]-self.times[0])

    def _draw(self, p):
        p.fillRect(self.rect(), G.QColor("#ffffff"))
        p.setPen(G.QColor("#161616"))
        if not self.times:
            p.drawText(self.rect(), C.Qt.AlignmentFlag.AlignCenter, "选择两份运行记录和共同信号")
            return
        pts = self.result.points
        if self.mode == "delta":
            series = [(self.colors[2], [q["delta"] for q in pts])]
        else:
            series = [(color, [q[s][self.mode] for q in pts]) for s,color in zip(("a","b"), self.colors)]
        limits = [(min(valid),max(valid)) for _, values in series if (valid := [v for v in values if v is not None])]
        if not limits:
            p.drawText(self.rect(), C.Qt.AlignmentFlag.AlignCenter, "此区间没有该信号的有效值")
            return
        lo, hi = min(v[0] for v in limits), max(v[1] for v in limits)
        pad = max((hi-lo)*.10, .05 if self.discrete else .001)
        lo, hi = lo-pad, hi+pad
        r = self.plot_rect()
        t0 = self.times[0]
        xscale = r.width()/max(1e-12,self.times[-1]-t0)
        def x(t):
            return r.left()+(t-t0)*xscale
        def y(v):
            return r.bottom() - (v-lo)/(hi-lo)*r.height()
        p.drawText(C.QPointF(r.left(), 18), self.result.unit or "未标单位")
        for i in range(5):
            v = lo + (hi-lo)*i/4
            yy = y(v)
            p.setPen(G.QColor("#e0e0e0"))
            p.drawLine(C.QPointF(r.left(), yy), C.QPointF(r.right(), yy))
            p.setPen(G.QColor("#393939"))
            p.drawText(C.QRectF(0, yy-10, r.left()-7, 20), C.Qt.AlignmentFlag.AlignRight|C.Qt.AlignmentFlag.AlignVCenter, f"{v:.4g}")
        for i in range(5):
            t = self.times[0] + (self.times[-1]-self.times[0])*i/4
            xx = x(t)
            p.drawText(C.QRectF(xx-35, r.bottom()+4, 70, 21), C.Qt.AlignmentFlag.AlignCenter, f"{t:.3g} s")
            if self.times[-1] == self.times[0]:
                break
        p.setRenderHint(G.QPainter.RenderHint.Antialiasing)
        if self.times[0] <= 0 <= self.times[-1]:
            p.setPen(G.QPen(G.QColor("#607785"), 1, C.Qt.PenStyle.DashLine))
            p.drawLine(C.QPointF(x(0), r.top()), C.QPointF(x(0), r.bottom()))
        for color, values in series:
            p.setPen(G.QPen(G.QColor(color), 2))
            path = G.QPainterPath()
            bucket, previous_pixel = [], None
            connected = False
            def flush():
                nonlocal connected
                if not bucket:
                    return
                # Keep first, last and extrema of the column in their original order.
                chosen = sorted({0, len(bucket)-1, min(range(len(bucket)), key=lambda j:bucket[j].y()),
                                  max(range(len(bucket)), key=lambda j:bucket[j].y())})
                for j in chosen:
                    if connected:
                        if self.mode == "target":
                            path.lineTo(bucket[j].x(),path.currentPosition().y())
                        path.lineTo(bucket[j])
                    else:
                        path.moveTo(bucket[j])
                        p.drawPoint(bucket[j])
                        connected = True
                bucket.clear()
            for t, v, sample in zip(self.times, values, pts):
                if sample.get("break_before"):
                    flush()
                    connected = False
                if v is None:
                    flush()
                    connected = False
                    continue
                point = C.QPointF(x(t), y(v))
                if self.discrete:
                    p.drawPoint(point)
                    continue
                pixel = int(point.x())
                if pixel != previous_pixel:
                    flush()
                bucket.append(point)
                previous_pixel = pixel
            flush()
            p.drawPath(path)

    def paintEvent(self, event):
        ratio = self.devicePixelRatioF()
        if self.background is None or self.background.devicePixelRatioF() != ratio:
            background = G.QPixmap(round(self.width()*ratio), round(self.height()*ratio))
            background.setDevicePixelRatio(ratio)
            painter = G.QPainter(background)
            try:
                self._draw(painter)
            finally:
                painter.end()
            self.background = background
        p = G.QPainter(self)
        p.drawPixmap(0, 0, self.background)
        if self.times and 0 <= self.index < len(self.times):
            r = self.plot_rect()
            xx = self._x(self.times[self.index])
            p.setPen(G.QPen(G.QColor("#161616"), 1, C.Qt.PenStyle.DashLine))
            p.drawLine(C.QPointF(xx,r.top()), C.QPointF(xx,r.bottom()))
        p.end()
